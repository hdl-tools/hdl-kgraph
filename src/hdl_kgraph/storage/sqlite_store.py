"""SQLite persistence (M1; schema v3 since M5).

Single-file, local-first storage of the knowledge graph:

* ``meta``  — schema_version, build root, built_at, tool_version,
  options_hash (fingerprint of the effective build inputs; an options change
  invalidates incremental updates)
* ``files`` — path, language, content_hash (drives M4 incremental rebuilds),
  size_bytes, parse_error_count, skipped_reason, warnings (JSON array of
  preprocessor diagnostics, so ``status --errors`` can report them after
  the fact)
* ``nodes`` — id, kind, name, qualified_name, file, line span, language,
  attrs (JSON)
* ``edges`` — src, dst, kind, confidence, attrs (JSON)
* ``file_irs`` — per-unit pass-1 IR, macro-event log, and spliced-header
  list (JSON via :mod:`hdl_kgraph.storage.ir_codec`); only units parsed
  standalone get rows. ``update`` re-links unchanged units from here.
* ``discrepancies`` — M7 enrichment findings: where native-frontend
  elaboration disagreed with the heuristic graph (only populated by
  ``build --enrich``). Surfaced by ``hdl-kgraph discrepancies``.

``save()`` is a full rewrite, written to a temp file (in WAL mode) and
atomically swapped into place with ``os.replace`` — concurrent readers (CLI
queries, the MCP server) never block on or observe a half-written database,
and a crashed build leaves the previous database intact. ``update`` reuses
stored IRs for unchanged files and persists the re-linked result through
``save_incremental()``, which diffs the new graph against the stored rows and
writes only the delta (UPSERT changed nodes/edges/file rows, delete vanished
ones) under a single WAL transaction — so a one-file edit pays a write cost
proportional to the change, not the whole design. Where SQLite cannot enable
WAL it is a full ``save()`` instead, which takes only a whole graph: the
bounded link's partial one is refused (:class:`PartialGraphError`) and
``update`` rebuilds. Migration policy: the
database is a derived cache. ``update``/``watch`` first try
:meth:`SqliteStore.migrate`, which upgrades an older schema in place when a
registered, IR-compatible ladder step exists (e.g. adding the ``summaries``
table); when no such step exists — a gap in the ladder or a change to the
persisted IR encoding (``ir_codec.IR_CODEC_VERSION``) — they fall back to a
full rebuild. Read commands stay read-only: ``load()`` still raises
:class:`SchemaVersionError` on a version mismatch until a writer migrates the
database. See ``docs/internals/schema-migrations.md``.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import time
import uuid
from collections import Counter, defaultdict
from collections.abc import Callable, Container, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import networkx as nx

from hdl_kgraph import __version__
from hdl_kgraph.enrich.base import Discrepancy
from hdl_kgraph.graph import primitives
from hdl_kgraph.graph.builder import _SCOPED_REF_KINDS, RefRecord
from hdl_kgraph.graph.clocks import SDC_CLOCK_EVIDENCE
from hdl_kgraph.graph.summary import BUILDERS
from hdl_kgraph.ids import file_node_id, is_placeholder, stub_node_id
from hdl_kgraph.parser.package_tasks import (
    CALLED_KINDS,
    CALLER_KINDS,
    PackageTask,
    has_facts,
    task_key,
)
from hdl_kgraph.schema import (
    CONFIDENCE_AMBIGUOUS,
    CONFIDENCE_RESOLVED,
    Edge,
    EdgeKind,
    Language,
    NodeKind,
)
from hdl_kgraph.storage.ir_codec import IR_CODEC_VERSION

# v9: clock summary carries cdc_analysis/alias_collapses (#176).
# v10: pass-1 IR gains MODPORT nodes and PROTOCOL nodes/SPEAKS_PROTOCOL edges
# (#170). Deliberately *no* 9 -> 10 ladder step: stored per-file IR blobs from
# an older build lack those nodes, and a reused unit would re-link without them,
# so the only correct upgrade is a re-parse (``update`` falls back to ``build``).
# v11: every node and pass-1 edge records the compilation unit that produced
# it (``nodes.unit`` / ``edges.unit``), apart from its source ``file``, and
# ``file_irs`` records the macro state each unit read (``macro_deps``) (#446).
# Deliberately *no* 10 -> 11 ladder step: a v10 database has no provenance, and
# the incremental link selects a re-parsed unit's rows by it, so the only
# correct upgrade is one full rebuild (``update`` falls back to ``build``).
SCHEMA_VERSION = "11"

#: The meta key that says the derived data (the summaries, the design-wide
#: TEST_COVERS edges and the SDC clock evidence) is current with the stored
#: rows (#454). Its value is everything else that data was computed from
#: (``pipeline.summary_inputs``): the settings and the tool. The transaction
#: that changes a node or edge row replaces it with a :data:`_REFRESHING`
#: marker, and only the refresh that marker belongs to puts it back, so an
#: interrupted or overtaken refresh is never taken for a current one.
SUMMARY_INPUTS_META = "summary_inputs"
_REFRESHING = "refreshing:"

#: Set while an ``update`` writes the database, cleared once every step after
#: the delta write succeeded (#446): a database still carrying it is not
#: claimed up to date, and the next ``update`` rebuilds it.
UPDATE_PENDING_META = "update_pending"

#: What every reader says of a database for which :func:`update_unfinished`
#: holds (#524). Another process may be writing it right now, so the text does
#: not claim that the update failed.
UNFINISHED_UPDATE_WARNING = (
    "an update of this database did not finish or is still running, so this answer may be "
    "out of date; if no update is running, run `hdl-kgraph update`"
)

#: Graph attribute of a graph that holds only part of the design (the delta of
#: ``graph.bounded_link``). Such a graph can only be applied to the database it
#: was linked against: :meth:`SqliteStore.save` refuses it (#494).
PARTIAL_GRAPH = "partial"

#: Why a partial graph cannot be written where SQLite does not enable WAL.
NOT_WAL_REASON = "the database is not in WAL mode and cannot be updated in place"

# How long a reader waits on a residual write lock before giving up.
_BUSY_TIMEOUT_MS = 5_000

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS files (
  path              TEXT PRIMARY KEY,
  language          TEXT NOT NULL,
  content_hash      TEXT NOT NULL,
  size_bytes        INTEGER NOT NULL,
  parse_error_count INTEGER NOT NULL DEFAULT 0,
  skipped_reason    TEXT,
  warnings          TEXT NOT NULL DEFAULT '[]',
  parse_errors      TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS nodes (
  id             TEXT PRIMARY KEY,
  kind           TEXT NOT NULL,
  name           TEXT NOT NULL,
  qualified_name TEXT NOT NULL DEFAULT '',
  file           TEXT NOT NULL DEFAULT '',
  line_start     INTEGER NOT NULL DEFAULT 0,
  line_end       INTEGER NOT NULL DEFAULT 0,
  language       TEXT NOT NULL DEFAULT 'unknown',
  attrs          TEXT NOT NULL DEFAULT '{}',
  unit           TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_nodes_kind_name ON nodes(kind, name);
CREATE INDEX IF NOT EXISTS idx_nodes_file ON nodes(file);
CREATE INDEX IF NOT EXISTS idx_nodes_unit ON nodes(unit);
CREATE TABLE IF NOT EXISTS edges (
  src        TEXT NOT NULL,
  dst        TEXT NOT NULL,
  kind       TEXT NOT NULL,
  confidence REAL NOT NULL DEFAULT 1.0,
  attrs      TEXT NOT NULL DEFAULT '{}',
  unit       TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_edges_src ON edges(src);
CREATE INDEX IF NOT EXISTS idx_edges_dst ON edges(dst);
CREATE INDEX IF NOT EXISTS idx_edges_unit ON edges(unit);
CREATE TABLE IF NOT EXISTS file_irs (
  path         TEXT PRIMARY KEY,
  ir           TEXT NOT NULL,
  macro_events TEXT NOT NULL DEFAULT '[]',
  included     TEXT NOT NULL DEFAULT '[]',
  macro_deps   TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS discrepancies (
  kind       TEXT NOT NULL,
  backend    TEXT NOT NULL,
  detail     TEXT NOT NULL DEFAULT '',
  node_id    TEXT NOT NULL DEFAULT '',
  src        TEXT NOT NULL DEFAULT '',
  dst        TEXT NOT NULL DEFAULT '',
  heuristic  TEXT NOT NULL DEFAULT '',
  elaborated TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS ref_index (
  file        TEXT NOT NULL,
  src_id      TEXT NOT NULL,
  edge_kind   TEXT NOT NULL,
  target_name TEXT NOT NULL,
  scoped      INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_ref_index_target ON ref_index(target_name);
CREATE INDEX IF NOT EXISTS idx_ref_index_file ON ref_index(file);
CREATE TABLE IF NOT EXISTS summaries (
  name    TEXT PRIMARY KEY,
  payload TEXT NOT NULL
);
"""


class PartialGraphError(RuntimeError):
    """A write would have replaced the database with a :data:`PARTIAL_GRAPH`
    (#494). Nothing was written; the message says why the graph could not be
    applied in place. The caller must rebuild."""


class DanglingEdgeError(RuntimeError):
    """An incremental write would have left an edge to a node that is not stored
    (#495). It was rolled back. The caller must rebuild."""

    def __init__(self, src: str, dst: str, kind: str) -> None:
        super().__init__(f"the update would leave a {kind} edge from {src} to the missing {dst}")


class SchemaVersionError(RuntimeError):
    """The database was written by an incompatible hdl-kgraph version."""


class DatabaseUnreadableError(SchemaVersionError):
    """SQLite cannot read the database where it is now (#525): it is in WAL mode,
    as a build leaves it, on a file system that cannot do WAL. To write it anew
    helps, as for another version's; *reason* says what is wrong without that."""

    def __init__(self, db_path: Path, reason: str) -> None:
        super().__init__(
            f"{db_path}: {reason}; run `hdl-kgraph build` to write it anew here, or "
            "copy it to a local directory"
        )
        self.reason = reason


def _marked_wal(db_path: Path) -> bool:
    """Whether the header of the file says WAL mode, read without SQLite."""
    try:
        with db_path.open("rb") as file:
            return file.read(20)[18:20] == b"\x02\x02"
    except OSError:
        return False


# --- Schema migration ladder (issue #74) ----------------------------------
#
# A ``SCHEMA_VERSION`` bump used to force a full re-parse of the whole design
# (the database is a derived cache). For a large design the cache *is* the
# expensive artifact, so an in-place upgrade is worth having when the change is
# purely additive. Each registered step upgrades the database from one schema
# version to the next with additive DDL only (new tables / columns). A
# transition that changed the persisted pass-1 IR encoding is deliberately
# *not* registered — a stored IR blob can't be ``ALTER``ed, so it still routes
# to a full rebuild (see :meth:`SqliteStore.migrate` and ``IR_CODEC_VERSION``).
#
# Only register a step here if an older database can be brought forward without
# re-deriving data: a new table the reader already treats as optional (e.g. an
# empty ``summaries`` table falls back to on-the-fly computation) is safe; a
# table the linker depends on for correctness is not.

MigrationFn = Callable[[sqlite3.Connection], None]


def _migrate_7_to_8(conn: sqlite3.Connection) -> None:
    """v7 -> v8: add the precomputed whole-design ``summaries`` table.

    Created empty; until the next build/update repopulates it, readers fall
    back to computing each summary from the graph (the same path a pre-v8
    database already takes), so the migrated database stays correct.

    Uses a single ``execute`` (not ``executescript``, which would implicitly
    commit the caller's migration transaction).
    """
    conn.execute(
        "CREATE TABLE IF NOT EXISTS summaries (  name    TEXT PRIMARY KEY,  payload TEXT NOT NULL)"
    )


def _migrate_8_to_9(conn: sqlite3.Connection) -> None:
    """v8 -> v9: drop the stale ``clock_domains`` summary (#176).

    A v8 payload predates ``cdc_analysis``/``alias_collapses``, and a reader
    that defaults a missing status would report a *collapsed* design as
    ``complete`` — the exact false clean bill this release exists to remove.
    Deleting the row makes ``load_summary`` return ``None``, so the reader falls
    through to the out-of-core ``clock_summary_sql``, which computes the new
    fields. No rebuild needed; the next build/update repopulates the row.

    Uses a single ``execute`` (not ``executescript``, which would implicitly
    commit the caller's migration transaction).
    """
    conn.execute("DELETE FROM summaries WHERE name = 'clock_domains'")


#: from_version -> (to_version, upgrade function). A contiguous chain up to
#: ``SCHEMA_VERSION`` is run in order; a gap (or an IR-codec change) routes to a
#: full rebuild instead.
_MIGRATIONS: dict[str, tuple[str, MigrationFn]] = {
    "7": ("8", _migrate_7_to_8),
    "8": ("9", _migrate_8_to_9),
    # "9" -> "10" intentionally unregistered: v10 changed pass-1 IR content
    # (MODPORT + PROTOCOL nodes, #170), which no DDL can back-fill.
    # "10" -> "11" intentionally unregistered: v11 adds the producing unit of
    # every row (#446), which an older database does not record.
}


@dataclass
class StoredUnit:
    """One compilation unit's persisted pass-1 results (the ``file_irs`` row).

    All three fields are JSON text — kept opaque here so unchanged units
    round-trip through ``update`` byte-for-byte without re-serialization.
    """

    ir: str  # FileIR (ir_codec.ir_to_json)
    macro_events: str  # `define/`undef log (ir_codec.macro_events_to_json)
    included: str  # JSON array of header relpaths spliced into this unit
    # The macro state the unit read but did not set (#446,
    # PreprocessedFile.macro_deps_json); "{}" for a unit without a preprocessor.
    macro_deps: str = "{}"


@dataclass
class FileMeta:
    """Per-file record persisted in the ``files`` table."""

    path: str
    language: Language
    content_hash: str
    size_bytes: int
    parse_error_count: int = 0
    skipped_reason: str | None = None  # None | 'size' | 'pragma_protect' | 'exclude'
    warnings: list[str] = field(default_factory=list)  # preprocessor diagnostics
    # ``file:line: message`` details (capped at parser.base.MAX_PARSE_ERRORS;
    # parse_error_count stays exact beyond the cap).
    parse_errors: list[str] = field(default_factory=list)


# -- row serialization (single source of truth) -------------------------------
# Both the full ``save()`` and the incremental ``save_incremental()`` build
# their rows here, so the two write paths can never drift on column order or
# JSON encoding (a drift would make the incremental row-diff see spurious or,
# worse, missed changes).


def _node_row(node_id: str, data: dict[str, object]) -> tuple[object, ...]:
    line_span = data["line_span"]
    return (
        node_id,
        data["kind"].value,  # type: ignore[attr-defined]
        data["name"],
        data["qualified_name"],
        data["file"],
        line_span[0],  # type: ignore[index]
        line_span[1],  # type: ignore[index]
        data["language"].value,  # type: ignore[attr-defined]
        json.dumps(data["attrs"], sort_keys=True),
        data.get("unit", ""),
    )


def _edge_row(src: str, dst: str, data: dict[str, object]) -> tuple[object, ...]:
    return (
        src,
        dst,
        data["kind"].value,  # type: ignore[attr-defined]
        data["confidence"],
        json.dumps(data["attrs"], sort_keys=True, default=list),
        data.get("unit", ""),
    )


def sdc_upgraded_attrs(attrs: str) -> str:
    """The attrs JSON of a CLOCKED_BY edge once an SDC ``create_clock`` backs
    it (#90); its confidence becomes ``CONFIDENCE_RESOLVED``."""
    upgraded = {**json.loads(attrs), "evidence": SDC_CLOCK_EVIDENCE}
    return json.dumps(upgraded, sort_keys=True, default=list)


def _file_row(f: FileMeta) -> tuple[object, ...]:
    return (
        f.path,
        f.language.value,
        f.content_hash,
        f.size_bytes,
        f.parse_error_count,
        f.skipped_reason,
        json.dumps(f.warnings),
        json.dumps(f.parse_errors),
    )


def _file_ir_row(path: str, unit: StoredUnit) -> tuple[object, ...]:
    return (path, unit.ir, unit.macro_events, unit.included, unit.macro_deps)


def _file_meta(row: tuple[Any, ...]) -> FileMeta:
    """Decode a ``SELECT * FROM files`` row — the inverse of :func:`_file_row`."""
    return FileMeta(
        path=row[0],
        language=Language(row[1]),
        content_hash=row[2],
        size_bytes=row[3],
        parse_error_count=row[4],
        skipped_reason=row[5],
        warnings=json.loads(row[6]),
        parse_errors=json.loads(row[7]),
    )


def _discrepancy_row(d: Discrepancy) -> tuple[object, ...]:
    return (d.kind, d.backend, d.detail, d.node_id, d.src, d.dst, d.heuristic, d.elaborated)


def _ref_index_row(rec: RefRecord) -> tuple[object, ...]:
    return (rec.file, rec.src_id, rec.edge_kind.value, rec.target_name, int(rec.scoped))


# -- row deserialization (single source of truth) -----------------------------
# Both the full-graph ``load()`` and the bounded ``storage.query`` reader build
# their in-memory nodes/edges here, so the read paths can never drift on how a
# stored row maps back to a graph node/edge.

#: The ``nodes`` columns in table order — every node read does ``SELECT`` of
#: exactly these so :func:`add_node_row` can unpack positionally.
NODE_COLUMNS = "id, kind, name, qualified_name, file, line_start, line_end, language, attrs"
#: The ``edges`` columns in table order, for :func:`add_edge_row`.
EDGE_COLUMNS = "src, dst, kind, confidence, attrs"
#: The producing compilation unit of a node or pass-1 edge (#446): the unit
#: (``file_irs.path``) whose IR first emitted it, which for a node a header
#: splices into its includer is the includer, not the header (``file``). ``''``
#: for what pass 2 synthesizes (stubs, resolved edges). Kept out of
#: :data:`NODE_COLUMNS` / :data:`EDGE_COLUMNS`, which the readers unpack.
UNIT_COLUMN = "unit"


def add_node_row(graph: nx.MultiDiGraph, row: tuple[Any, ...]) -> str:
    """Add one ``nodes`` row (in :data:`NODE_COLUMNS` order) to *graph*."""
    node_id, kind, name, qualified_name, file, line_start, line_end, language, attrs = row
    graph.add_node(
        node_id,
        kind=NodeKind(kind),
        name=name,
        qualified_name=qualified_name,
        file=file,
        line_span=(line_start, line_end),
        language=Language(language),
        attrs=json.loads(attrs),
    )
    return str(node_id)


def add_edge_row(graph: nx.MultiDiGraph, row: tuple[Any, ...]) -> None:
    """Add one ``edges`` row (in :data:`EDGE_COLUMNS` order) to *graph*."""
    src, dst, kind, confidence, attrs = row
    graph.add_edge(src, dst, kind=EdgeKind(kind), confidence=confidence, attrs=json.loads(attrs))


def add_node_row_with_unit(graph: nx.MultiDiGraph, row: tuple[Any, ...]) -> str:
    """:func:`add_node_row` for a row with :data:`UNIT_COLUMN` appended; the
    unit lands in the node data as ``unit`` when not empty (#446)."""
    node_id = add_node_row(graph, row[:-1])
    if row[-1]:
        graph.nodes[node_id]["unit"] = row[-1]
    return node_id


def add_edge_row_with_unit(graph: nx.MultiDiGraph, row: tuple[Any, ...]) -> None:
    """:func:`add_edge_row` for a row with :data:`UNIT_COLUMN` appended (#446)."""
    src, dst, kind, confidence, attrs, unit = row
    data: dict[str, Any] = {"kind": EdgeKind(kind), "confidence": confidence}
    data["attrs"] = json.loads(attrs)
    if unit:
        data["unit"] = unit
    graph.add_edge(src, dst, **data)


def _meta_rows(root: Path, options_hash: str) -> list[tuple[str, str]]:
    return [
        ("schema_version", SCHEMA_VERSION),
        ("ir_codec_version", IR_CODEC_VERSION),
        ("root", str(root.resolve())),
        ("built_at", datetime.now(timezone.utc).isoformat(timespec="seconds")),
        ("tool_version", __version__),
        ("options_hash", options_hash),
    ]


class SqliteStore:
    """Saves and loads the knowledge graph at a fixed database path."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        # Set by save_incremental(): {nodes_upserted, nodes_deleted,
        # edge_srcs_rewritten} for the last incremental write (None after a
        # full save or before any write). Used by scripts/bench_incremental.py
        # to assert write cost scales with the change, not the design size.
        self.last_write_stats: dict[str, int] | None = None
        # The SUMMARY_INPUTS_META marker of the refresh this store owes (#454).
        self._refresh_marker = ""

    def save(
        self,
        graph: nx.MultiDiGraph,
        files: list[FileMeta],
        root: Path,
        units: dict[str, StoredUnit] | None = None,
        options_hash: str = "",
        discrepancies: list[Discrepancy] | None = None,
        ref_records: list[RefRecord] | None = None,
        summaries: dict[str, str] | None = None,
        summary_inputs: str | None = None,
    ) -> None:
        """Write the full graph to a sibling temp file, then swap it into place.

        The live database is never written directly: readers see either the
        old or the new complete database, and a crashed build leaves the
        previous one intact (plus a harmless ``.tmp`` leftover).
        *summary_inputs* is what *summaries* were computed from besides the
        graph (:data:`SUMMARY_INPUTS_META`). Raises :class:`PartialGraphError`,
        with nothing written, when *graph* is not the whole design.
        """
        if graph.graph.get(PARTIAL_GRAPH):
            raise PartialGraphError("a partial graph cannot replace the database")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.db_path.with_name(self.db_path.name + ".tmp")
        _unlink_db(tmp_path)  # leftover (db + sidecars) from a crashed build
        conn = sqlite3.connect(tmp_path)
        try:
            # Build in WAL mode so the persisted database is already WAL: a
            # later incremental write never has to switch the journal mode
            # (which is impossible while a reader holds the database open), so
            # it can never block on a concurrent reader.
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(_SCHEMA)
            conn.executemany(
                "INSERT INTO meta (key, value) VALUES (?, ?)",
                _meta_rows(root, options_hash),
            )
            if summaries is not None and summary_inputs is not None:
                _put_meta(conn, SUMMARY_INPUTS_META, summary_inputs)
            conn.executemany(
                "INSERT INTO file_irs VALUES (?, ?, ?, ?, ?)",
                [_file_ir_row(path, unit) for path, unit in (units or {}).items()],
            )
            conn.executemany(
                "INSERT INTO files VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [_file_row(f) for f in files],
            )
            conn.executemany(
                "INSERT INTO nodes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [_node_row(node_id, data) for node_id, data in graph.nodes(data=True)],
            )
            conn.executemany(
                "INSERT INTO edges VALUES (?, ?, ?, ?, ?, ?)",
                [_edge_row(src, dst, data) for src, dst, data in graph.edges(data=True)],
            )
            conn.executemany(
                "INSERT INTO discrepancies VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [_discrepancy_row(d) for d in (discrepancies or [])],
            )
            conn.executemany(
                "INSERT INTO ref_index VALUES (?, ?, ?, ?, ?)",
                [_ref_index_row(r) for r in (ref_records or [])],
            )
            conn.executemany(
                "INSERT INTO summaries (name, payload) VALUES (?, ?)",
                list((summaries or {}).items()),
            )
            conn.commit()
            # Fold the WAL back into the main file so the temp database is a
            # self-contained single file ready for the atomic swap.
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            conn.close()  # last connection closing also drops the WAL sidecars
        _replace_into_place(tmp_path, self.db_path)
        # A prior incremental update may have left WAL sidecars beside the live
        # database; they belong to the now-replaced inode, so a reader must not
        # apply them to the fresh file.
        for suffix in ("-wal", "-shm"):
            with contextlib.suppress(OSError):
                self.db_path.with_name(self.db_path.name + suffix).unlink(missing_ok=True)
        self.last_write_stats = None

    def save_incremental(
        self,
        graph: nx.MultiDiGraph,
        files: list[FileMeta],
        root: Path,
        units: dict[str, StoredUnit] | None = None,
        options_hash: str = "",
        discrepancies: list[Discrepancy] | None = None,
        ref_records: list[RefRecord] | None = None,
        summaries: dict[str, str] | None = None,
        touched_files: set[str] | None = None,
        affected_srcs: set[str] | None = None,
        summary_inputs: str | None = None,
    ) -> None:
        """Write only the rows that changed since the stored build, in place.

        ``update`` re-links the full graph but usually touches few files. This
        diffs the new graph against the stored rows and writes just the delta,
        so the write cost scales with the change rather than the design size
        (the full ``save()`` rewrites every row every time). The write runs in
        WAL mode under a single ``BEGIN IMMEDIATE`` transaction: a concurrent
        reader never blocks the writer, and a crash mid-write rolls back to the
        previous database. Falls back to a full :meth:`save` when the database
        is missing, foreign, on an incompatible schema, or cannot use WAL; a
        :data:`PARTIAL_GRAPH` raises :class:`PartialGraphError` instead (#494).

        The loaded result is identical to a full ``save()`` of the same graph;
        this is the contract ``test_update_graph_matches_full_rebuild`` pins.

        A write that changes no node or edge, with *summary_inputs* equal to the stored
        :data:`SUMMARY_INPUTS_META`, leaves the derived data as it is and says
        so (:attr:`derived_kept`, #454, #817). After any other write the caller must
        refresh it, and end with :meth:`save_summaries` or
        :meth:`mark_summaries_current`.
        """

        partial = bool(graph.graph.get(PARTIAL_GRAPH))
        if partial and (touched_files is None or affected_srcs is None):
            # Unscoped, the delta would delete every row the graph lacks.
            raise PartialGraphError("a partial graph needs the scope of its delta")

        def full_save(why: str) -> None:
            if partial:
                raise PartialGraphError(why)
            self.save(
                graph, files, root, units, options_hash, discrepancies, ref_records, summaries
            )
            self.begin_summary_refresh()  # the caller ends it, as after a delta

        if not self.db_path.is_file():
            full_save("the database was removed during the update")
            return
        conn = sqlite3.connect(self.db_path)
        conn.isolation_level = None  # we drive BEGIN/COMMIT explicitly
        try:
            conn.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
            try:
                self._check_version(conn)
            except SchemaVersionError as exc:
                conn.close()
                full_save(f"the database changed during the update: {exc}")
                return
            mode = conn.execute("PRAGMA journal_mode = WAL").fetchone()
            if mode is None or str(mode[0]).lower() != "wal":
                # WAL could not be enabled (e.g. a filesystem without shared-
                # memory support). An in-place BEGIN IMMEDIATE here could block
                # a concurrent reader, so fall back to the full save(), whose
                # os.replace swap is non-blocking regardless of journal mode.
                conn.close()
                full_save(NOT_WAL_REASON)
                return
            conn.execute("BEGIN IMMEDIATE")
            try:
                stats = _apply_delta(
                    conn,
                    graph,
                    files,
                    root,
                    units,
                    options_hash,
                    discrepancies,
                    ref_records,
                    summaries,
                    touched_files,
                    affected_srcs,
                    summary_inputs,
                )
                if not stats.get("derived_kept"):
                    self._mark_refreshing(conn)
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            # Keep the WAL sidecar near-empty so a later full save() never
            # risks applying stale frames to the swapped-in file.
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            self.last_write_stats = stats
        finally:
            conn.close()

    def holds(self, graph: nx.MultiDiGraph, summary_inputs: str) -> bool:
        """Whether every node and edge of the whole design *graph* is stored, and no
        other, and the derived data is current for *summary_inputs* (#817): then it
        need not be computed again. Stops at the first difference."""
        if graph.graph.get(PARTIAL_GRAPH) or not self.db_path.is_file():
            return False
        try:
            with self._connect() as conn:
                return _derived_current(conn, summary_inputs) and _holds_rows(conn, graph)
        except (SchemaVersionError, sqlite3.Error):
            return False  # the write that follows deals with it

    @property
    def derived_kept(self) -> bool:
        """Whether the last :meth:`save_incremental` left the derived data in
        place because nothing it is computed from changed (#454)."""
        return bool((self.last_write_stats or {}).get("derived_kept"))

    def _mark_refreshing(self, conn: sqlite3.Connection) -> None:
        """Say in *conn*'s transaction that the derived data is out of date."""
        self._refresh_marker = _REFRESHING + uuid.uuid4().hex
        _put_meta(conn, SUMMARY_INPUTS_META, self._refresh_marker)

    def begin_summary_refresh(self) -> None:
        """Mark the summaries out of date before a refresh no row write started."""
        conn = sqlite3.connect(self.db_path)
        try:
            self._mark_refreshing(conn)
            conn.commit()
        finally:
            conn.close()

    def _end_refresh(self, conn: sqlite3.Connection, summary_inputs: str) -> None:
        """Record that the derived data is current, in *conn*'s transaction,
        unless another writer began a refresh since this store's marker: then
        it stays marked out of date, and the next ``update`` rebuilds."""
        done = conn.execute(
            "UPDATE meta SET value = ? WHERE key = ? AND value = ?",
            (summary_inputs, SUMMARY_INPUTS_META, self._refresh_marker),
        )
        if done.rowcount == 0:
            self._mark_refreshing(conn)

    def mark_summaries_current(self, summary_inputs: str) -> None:
        """End a refresh whose summaries :meth:`save_incremental` wrote."""
        conn = sqlite3.connect(self.db_path)
        try:
            self._end_refresh(conn, summary_inputs)
            conn.commit()
        finally:
            conn.close()

    @contextlib.contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """A read-only connection that waits out a concurrent writer and is
        closed deterministically (an open handle blocks the ``save()`` swap on
        Windows).

        Opened ``mode=ro`` via a file: URI so a read can never create or write
        the database — without it, a plain ``connect`` to a path that a
        concurrent rebuild has momentarily removed would silently materialize an
        empty database. All writers (``save``/``save_incremental``) use their own
        connections, so this only constrains the read paths.
        """
        uri = f"file:{self.db_path.resolve().as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        try:
            conn.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
            yield conn
        finally:
            conn.close()

    def in_wal_mode(self) -> bool:
        """Whether the database is in WAL mode, as :meth:`save` leaves it
        wherever SQLite can enable WAL (#494)."""
        with self._connect() as conn:
            row = conn.execute("PRAGMA journal_mode").fetchone()
        return row is not None and str(row[0]).lower() == "wal"

    def migrate(self) -> str:
        """Upgrade an older-schema database to ``SCHEMA_VERSION`` in place when a
        registered, IR-compatible migration path exists.

        Returns one of:

        * ``"absent"``   — no database file;
        * ``"current"``  — already at ``SCHEMA_VERSION``;
        * ``"migrated"`` — brought forward in place;
        * ``"rebuild"``  — no registered path, a changed IR codec, or a
          foreign/garbage file; the caller should fall back to a full rebuild.

        Never raises on a version/format problem — it reports ``"rebuild"`` and
        leaves the database untouched. Read paths are unaffected: they stay
        read-only and still raise :class:`SchemaVersionError` until a writer
        (``update``/``watch``) migrates the database.
        """
        if not self.db_path.is_file():
            return "absent"
        conn = sqlite3.connect(self.db_path)
        conn.isolation_level = None  # drive BEGIN/COMMIT explicitly
        try:
            conn.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
            try:
                meta = dict(conn.execute("SELECT key, value FROM meta"))
            except sqlite3.DatabaseError:
                return "rebuild"  # foreign / garbage / missing meta table
            version = meta.get("schema_version")
            if version == SCHEMA_VERSION:
                return "current"
            if version is None:
                return "rebuild"
            # Build a contiguous chain version -> ... -> SCHEMA_VERSION.
            chain: list[MigrationFn] = []
            cur = version
            seen: set[str] = set()
            while cur != SCHEMA_VERSION:
                step = _MIGRATIONS.get(cur)
                if step is None or cur in seen:
                    return "rebuild"  # no registered path (or a cycle)
                seen.add(cur)
                chain.append(step[1])
                cur = step[0]
            # A change to the persisted IR encoding can't be migrated in place.
            # Databases written before this feature carry no ir_codec_version
            # key; trust the registered chain for them (only IR-compatible steps
            # are ever registered).
            stored_codec = meta.get("ir_codec_version")
            if stored_codec is not None and stored_codec != IR_CODEC_VERSION:
                return "rebuild"
            mode = conn.execute("PRAGMA journal_mode = WAL").fetchone()
            if mode is None or str(mode[0]).lower() != "wal":
                return "rebuild"  # can't safely write in place; rebuild instead
            conn.execute("BEGIN IMMEDIATE")
            try:
                for fn in chain:
                    fn(conn)
                # The steps may change what the summaries hold (#454).
                conn.execute("DELETE FROM meta WHERE key = ?", (SUMMARY_INPUTS_META,))
                conn.executemany(
                    "INSERT INTO meta (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    [
                        ("schema_version", SCHEMA_VERSION),
                        ("ir_codec_version", IR_CODEC_VERSION),
                    ],
                )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            return "migrated"
        finally:
            conn.close()

    def _check_version(self, conn: sqlite3.Connection) -> dict[str, str]:
        try:
            meta = dict(conn.execute("SELECT key, value FROM meta"))
        except sqlite3.DatabaseError as exc:
            # OperationalError is a DatabaseError subclass: re-raise transient
            # problems (e.g. 'database is locked'), but remap a missing meta
            # table ('no such table') or a non-SQLite/foreign file ('file is
            # not a database') to the schema error so callers fall back to a
            # full rebuild; likewise a WAL database where SQLite has no
            # shared memory ('unable to open database file', #525).
            message = str(exc).lower()
            if "no such table" not in message and "not a database" not in message:
                # A damaged file is no OperationalError: a copy would not help it.
                if (
                    isinstance(exc, sqlite3.OperationalError)
                    and "locked" not in message
                    and _marked_wal(self.db_path)
                ):
                    raise DatabaseUnreadableError(
                        self.db_path,
                        f"the database cannot be read here: {exc} (it is in SQLite's WAL "
                        "mode, which needs shared memory and a writable directory)",
                    ) from exc
                raise
            raise SchemaVersionError(f"{self.db_path} is not an hdl-kgraph database") from exc
        version = meta.get("schema_version")
        if version != SCHEMA_VERSION:
            raise SchemaVersionError(
                f"{self.db_path} has graph schema version {version!r}; this "
                f"hdl-kgraph expects {SCHEMA_VERSION!r}. Re-run `hdl-kgraph build`."
            )
        return meta

    def load_meta(self) -> dict[str, str]:
        """Load the meta key/values (checking the schema version)."""
        with self._connect() as conn:
            return self._check_version(conn)

    def unfinished_update_warning(self) -> str | None:
        """:data:`UNFINISHED_UPDATE_WARNING` if it applies (#524)."""
        return UNFINISHED_UPDATE_WARNING if update_unfinished(self.load_meta()) else None

    def load_file_hashes(self) -> dict[str, str]:
        """path -> content_hash for every stored file record."""
        with self._connect() as conn:
            self._check_version(conn)
            return dict(conn.execute("SELECT path, content_hash FROM files"))

    def load_file_metas(self) -> list[FileMeta]:
        """Every stored :class:`FileMeta`, without hydrating the graph.

        The same list :meth:`load` returns as its second element — but reading
        the ``files`` table alone, so a caller that only needs the source
        inventory (``bench``) does not pay for a whole-graph load.
        """
        with self._connect() as conn:
            self._check_version(conn)
            return [_file_meta(row) for row in conn.execute("SELECT * FROM files")]

    def load_file_warnings(self) -> dict[str, list[str]]:
        """path -> preprocessor warnings, for files that have any.

        ``update`` carries these forward for units re-linked from stored IRs
        without re-running the preprocessor.
        """
        with self._connect() as conn:
            self._check_version(conn)
            return {
                path: json.loads(warnings)
                for path, warnings in conn.execute(
                    "SELECT path, warnings FROM files WHERE warnings != '[]'"
                )
            }

    def load_file_errors(self) -> dict[str, tuple[int, list[str]]]:
        """path -> (parse_error_count, parse_error details), for files that have any.

        ``update`` carries these forward for clean units it does not re-decode on
        the selective bounded path (the parse-error telemetry otherwise lives only
        in the stored IR).
        """
        with self._connect() as conn:
            self._check_version(conn)
            return {
                path: (count, json.loads(errors))
                for path, count, errors in conn.execute(
                    "SELECT path, parse_error_count, parse_errors FROM files "
                    "WHERE parse_error_count != 0"
                )
            }

    def load_dependency_graph(self) -> nx.MultiDiGraph:
        """The preprocessor-dependency subgraph (M4 dirty closure).

        Only INCLUDES / DEFINES_MACRO / USES_MACRO edges and FILE / MACRO /
        INCLUDE_FILE nodes — a fraction of the full graph, so ``update``
        skips rehydrating everything else.
        """
        with self._connect() as conn:
            self._check_version(conn)
            graph = nx.MultiDiGraph()
            for node_id, kind, name, attrs in conn.execute(
                "SELECT id, kind, name, attrs FROM nodes WHERE kind IN (?, ?, ?)",
                (NodeKind.FILE.value, NodeKind.MACRO.value, NodeKind.INCLUDE_FILE.value),
            ):
                graph.add_node(node_id, kind=NodeKind(kind), name=name, attrs=json.loads(attrs))
            for src, dst, kind in conn.execute(
                "SELECT src, dst, kind FROM edges WHERE kind IN (?, ?, ?)",
                (
                    EdgeKind.INCLUDES.value,
                    EdgeKind.DEFINES_MACRO.value,
                    EdgeKind.USES_MACRO.value,
                ),
            ):
                if src in graph and dst in graph:
                    graph.add_edge(src, dst, kind=EdgeKind(kind))
            # #484: the headers a unit depends on though the graph has no
            # INCLUDES edge to them (a text that was tried and rejected).
            for path, deps in conn.execute(
                "SELECT path, macro_deps FROM file_irs "
                "WHERE json_extract(macro_deps, '$.fallback') IS NOT NULL"
            ):
                other = json.loads(deps)["fallback"]
                for header in other["included"]:
                    # A header without a FILE node is no build input.
                    if file_node_id(header) in graph:
                        graph.add_edge(
                            file_node_id(path), file_node_id(header), kind=EdgeKind.INCLUDES
                        )
                for name in other["unresolved"]:
                    stub = stub_node_id(NodeKind.INCLUDE_FILE, name)
                    graph.add_node(
                        stub, kind=NodeKind.INCLUDE_FILE, name=name, attrs={"unresolved": True}
                    )
                    graph.add_edge(file_node_id(path), stub, kind=EdgeKind.INCLUDES)
            return graph

    def load_package_task_facts(
        self,
    ) -> tuple[list[tuple[str, str, str, PackageTask]], list[tuple[str, str, list[str]]]]:
        """The stored facts of package calls (#284, #576): ``(tasks, callers)``.

        *tasks* are ``(id, file, key, declaration)`` of the TASK and FUNCTION nodes
        that calls in other files may reach (:func:`task_key`); *callers* ``(id, file,
        task_calls)`` of the processes and design units that looked up another file's
        subroutine."""
        tasks: list[tuple[str, str, str, PackageTask]] = []
        callers: list[tuple[str, str, list[str]]] = []
        with self._connect() as conn:
            self._check_version(conn)
            for node_id, file, qualified, attrs in conn.execute(
                "SELECT id, file, qualified_name, attrs FROM nodes "
                "WHERE kind IN (?, ?, ?) "
                "AND (attrs LIKE '%\"arguments\"%' OR attrs LIKE '%\"event\"%')",
                [kind.value for kind in CALLED_KINDS],
            ):
                held = json.loads(attrs)
                if has_facts(held):
                    tasks.append((node_id, file, task_key(qualified, held), PackageTask.of(held)))
            for node_id, file, attrs in conn.execute(
                "SELECT id, file, attrs FROM nodes "
                f"WHERE kind IN ({', '.join('?' * len(CALLER_KINDS))}) "
                "AND attrs LIKE '%\"task_calls\"%'",
                [kind.value for kind in CALLER_KINDS],
            ):
                keys = json.loads(attrs).get("task_calls")
                if isinstance(keys, list):
                    callers.append((node_id, file, [str(k) for k in keys]))
        return tasks, callers

    def load_primitive_facts(
        self, names: Iterable[str]
    ) -> list[tuple[str, str, str, primitives.Declared]]:
        """The stored declarations of the user-defined primitives and of *names*,
        those of modules too (#629): ``(id, unit, name, declaration)``."""
        query = "SELECT id, unit, name, kind, file, attrs FROM nodes WHERE kind"
        with self._connect() as conn:
            self._check_version(conn)
            rows = conn.execute(f"{query} = ?", (NodeKind.PRIMITIVE.value,)).fetchall()
            kinds = sorted(kind.value for kind in primitives.MODULE_KINDS)
            marks = ", ".join("?" * len(kinds))
            for name in sorted({row[2] for row in rows}.union(names)):
                rows += conn.execute(f"{query} IN ({marks}) AND name = ?", (*kinds, name))
        out: list[tuple[str, str, str, primitives.Declared]] = []
        for node_id, unit, name, kind, file, stored in rows:
            attrs = json.loads(stored)
            if not attrs.get("unresolved"):
                declared = primitives.Declared.of(NodeKind(kind), file, attrs)
                out.append((node_id, unit, name, declared))
        return out

    def load_instances_of(self, names: Container[str]) -> list[tuple[str, str, str]]:
        """``(id, file, target)`` of the instances whose target is one of *names*."""
        with self._connect() as conn:
            self._check_version(conn)
            rows = conn.execute(
                "SELECT id, file, json_extract(attrs, '$.target') FROM nodes WHERE kind = ?",
                (NodeKind.INSTANCE.value,),
            )
            return [(node_id, file, target) for node_id, file, target in rows if target in names]

    def load_units(self) -> dict[str, StoredUnit]:
        """Load the per-unit pass-1 IRs persisted for incremental updates."""
        with self._connect() as conn:
            self._check_version(conn)
            return {
                path: StoredUnit(ir=ir, macro_events=events, included=included, macro_deps=deps)
                for path, ir, events, included, deps in conn.execute("SELECT * FROM file_irs")
            }

    def unit_count(self) -> int:
        """How many compilation units have a stored pass-1 IR."""
        with self._connect() as conn:
            self._check_version(conn)
            return int(conn.execute("SELECT COUNT(*) FROM file_irs").fetchone()[0])

    def load_macro_events(self) -> dict[str, tuple[str, str, str]]:
        """``path -> (macro_events, included, macro_deps)`` for every stored unit, **without**
        the large ``ir`` blob (#119 selective decode).

        The bounded `update` path must still replay each clean unit's macro events
        in compile order (the shared preprocessor table feeds dirty re-parses), but
        only needs the small columns to do so — the full IR is decoded later, and
        only for the dirty/affected units (:meth:`load_units_for`)."""
        with self._connect() as conn:
            self._check_version(conn)
            return {
                path: (events, included, deps)
                for path, events, included, deps in conn.execute(
                    "SELECT path, macro_events, included, macro_deps FROM file_irs"
                )
            }

    def load_units_without_macro_deps(self) -> list[str]:
        """The preprocessed units whose row lacks the macro state they read.

        Before #483 a caller of another file's package task was stored so.
        ``{}`` is the normal value of a unit without a preprocessor only; a
        preprocessed one that read no macro has ``{"expanded": {}, "tested": {}}``."""
        with self._connect() as conn:
            self._check_version(conn)
            return [
                path
                for (path,) in conn.execute(
                    "SELECT path FROM file_irs JOIN files USING (path) "
                    "WHERE macro_deps = '{}' AND language IN (?, ?) ORDER BY path",
                    (Language.VERILOG.value, Language.SYSTEMVERILOG.value),
                )
            ]

    def load_units_without_fallback_includes(self, note: str) -> list[str]:
        """The units that tried other texts than the both-branches one (their
        warnings hold *note*) before their headers were recorded (#484)."""
        with self._connect() as conn:
            self._check_version(conn)
            return [
                path
                for (path,) in conn.execute(
                    "SELECT path FROM file_irs JOIN files USING (path) "
                    "WHERE instr(warnings, ?) AND json_extract(macro_deps, '$.fallback') IS NULL "
                    "ORDER BY path",
                    (note,),
                )
            ]

    def load_include_records(
        self,
    ) -> dict[str, tuple[dict[str, dict[str, str | None]], dict[str, str]]]:
        """``path -> (includes, headers)`` as :meth:`PreprocessedFile.macro_deps_json`
        stored them, for each unit that has an include (#543)."""
        with self._connect() as conn:
            self._check_version(conn)
            return {
                path: (json.loads(includes), json.loads(headers))
                for path, includes, headers in conn.execute(
                    "SELECT path, json_extract(macro_deps, '$.includes'), "
                    "json_extract(macro_deps, '$.headers') FROM file_irs "
                    "WHERE json_extract(macro_deps, '$.includes') IS NOT NULL ORDER BY path"
                )
            }

    def load_units_without_include_records(self) -> list[str]:
        """The units that have an include, but were stored before what it reads
        was recorded (#543)."""
        with self._connect() as conn:
            self._check_version(conn)
            return [
                path
                for (path,) in conn.execute(
                    "SELECT path FROM file_irs "
                    "WHERE json_extract(macro_deps, '$.includes') IS NULL "
                    "AND (included != '[]' OR EXISTS (SELECT 1 FROM edges "
                    "JOIN files ON files.path = file_irs.path "
                    "WHERE src = ? || file_irs.path AND kind = ? AND language IN (?, ?))) "
                    "ORDER BY path",
                    (
                        file_node_id(""),
                        EdgeKind.INCLUDES.value,
                        Language.VERILOG.value,
                        Language.SYSTEMVERILOG.value,
                    ),
                )
            ]

    def load_units_sharing_declarations(self) -> list[str]:
        """The units that declare a node another scope declares too: they
        splice one header into like-named modules (#497)."""
        with self._connect() as conn:
            self._check_version(conn)
            return [
                unit
                for (unit,) in conn.execute(
                    "SELECT DISTINCT e.unit FROM edges e JOIN file_irs f ON f.path = e.unit "
                    "WHERE e.kind = ? AND e.dst IN (SELECT dst FROM edges "
                    "WHERE kind = ? AND unit != '' GROUP BY dst HAVING COUNT(DISTINCT src) > 1) "
                    "ORDER BY e.unit",
                    (EdgeKind.DECLARES.value, EdgeKind.DECLARES.value),
                )
            ]

    def load_units_with_sdc_objects(self) -> list[str]:
        """The SDC files with a clock, a ``set_false_path`` or a
        ``set_case_analysis`` (#521, #582)."""
        with self._connect() as conn:
            self._check_version(conn)
            return [
                unit
                for (unit,) in conn.execute(
                    "SELECT DISTINCT n.file FROM nodes n JOIN file_irs f ON f.path = n.file "
                    "WHERE n.kind = ? OR (n.kind = ? AND "
                    "json_extract(n.attrs, '$.set_type') IN ('false_path', 'case_analysis')) "
                    "ORDER BY n.file",
                    (NodeKind.CLOCK.value, NodeKind.TIMING_CONSTRAINT.value),
                )
            ]

    def has_slash_names(self) -> bool:
        """Whether some instance has a ``/`` in its own name (``\\m/u1``, #529)."""
        with self._connect() as conn:
            self._check_version(conn)
            row = conn.execute(
                "SELECT 1 FROM nodes WHERE kind = ? AND name LIKE '%/%' LIMIT 1",
                (NodeKind.INSTANCE.value,),
            ).fetchone()
            return row is not None

    def load_units_with_clock_names(self) -> list[str]:
        """The SDC and UPF files that create or name a clock, or a power domain
        (#531)."""
        with self._connect() as conn:
            self._check_version(conn)
            return [
                unit
                for (unit,) in conn.execute(
                    "SELECT DISTINCT n.file FROM nodes n JOIN file_irs f ON f.path = n.file "
                    "WHERE n.kind IN (?, ?) OR (n.kind = ? AND "
                    "json_extract(n.attrs, '$.set_type') IN ('false_path', 'clock_groups')) "
                    "ORDER BY n.file",
                    (
                        NodeKind.CLOCK.value,
                        NodeKind.POWER_DOMAIN.value,
                        NodeKind.TIMING_CONSTRAINT.value,
                    ),
                )
            ]

    def load_units_overrating_undeclared_nets(self) -> list[str]:
        """The units with a dataflow edge to an undeclared net that is rated as
        one to a declared net (#496). A clock edge an SDC ``create_clock`` backs
        is rated by that."""
        net = stub_node_id(NodeKind.SIGNAL, "")
        kinds = sorted(kind.value for kind in _SCOPED_REF_KINDS)
        placeholders = ", ".join("?" for _ in kinds)
        with self._connect() as conn:
            self._check_version(conn)
            return [
                unit
                for (unit,) in conn.execute(
                    "SELECT DISTINCT n.unit FROM edges e JOIN nodes n ON n.id = e.src "
                    "JOIN file_irs f ON f.path = n.unit "
                    f"WHERE e.dst >= ? AND e.dst < ? AND e.kind IN ({placeholders}) "
                    "AND e.confidence > ? "
                    "AND COALESCE(json_extract(e.attrs, '$.evidence'), '') != ? ORDER BY n.unit",
                    (
                        net,
                        net[:-1] + ";",
                        *kinds,
                        CONFIDENCE_AMBIGUOUS,
                        SDC_CLOCK_EVIDENCE,
                    ),
                )
            ]

    def load_units_with_undeclared_orphans(self) -> list[str]:
        """The units that refer to an undeclared net no module declares (#495)."""
        net = stub_node_id(NodeKind.SIGNAL, "")
        with self._connect() as conn:
            self._check_version(conn)
            return [
                unit
                for (unit,) in conn.execute(
                    "SELECT DISTINCT n.unit FROM edges e JOIN nodes n ON n.id = e.src "
                    "JOIN file_irs f ON f.path = n.unit WHERE e.dst IN "
                    "(SELECT id FROM nodes WHERE id >= ? AND id < ? AND NOT EXISTS "
                    "(SELECT 1 FROM edges d WHERE d.dst = nodes.id AND d.kind = ?)) "
                    "ORDER BY n.unit",
                    (net, net[:-1] + ";", EdgeKind.DECLARES.value),
                )
            ]

    def load_units_with_vhdl_assignments(self) -> list[str]:
        """The units with a concurrent VHDL assignment that reads a net: before
        #519 one that waits for a clock edge was stored like any other."""
        with self._connect() as conn:
            self._check_version(conn)
            return [
                unit
                for (unit,) in conn.execute(
                    "SELECT DISTINCT n.unit FROM nodes n JOIN file_irs f ON f.path = n.unit "
                    "WHERE n.kind = ? AND n.language = ? "
                    "AND json_extract(n.attrs, '$.style') = 'concurrent_assignment' "
                    "AND EXISTS (SELECT 1 FROM edges e WHERE e.src = n.id AND e.kind = ?) "
                    "ORDER BY n.unit",
                    (NodeKind.PROCESS.value, Language.VHDL.value, EdgeKind.READS.value),
                )
            ]

    def load_units_with_port_expressions(self) -> list[str]:
        """The units with an instance connection that is more than one name:
        before #520 its facts were not recorded."""
        with self._connect() as conn:
            self._check_version(conn)
            return [
                unit
                for (unit,) in conn.execute(
                    "SELECT DISTINCT n.unit FROM edges e JOIN nodes n ON n.id = e.src "
                    "JOIN file_irs f ON f.path = n.unit WHERE e.kind = ? "
                    "AND trim(json_extract(e.attrs, '$.expr_text')) GLOB '*[^A-Za-z0-9_$]*' "
                    "ORDER BY n.unit",
                    (EdgeKind.CONNECTS.value,),
                )
            ]

    def load_unclear_clocks(self) -> list[tuple[str, int, list[str]]]:
        """``(file, line, edge terms)`` of each process with several edges and
        no clear clock (#631)."""
        with self._connect() as conn:
            self._check_version(conn)
            return [
                (file, line, json.loads(terms))
                for file, line, terms in conn.execute(
                    "SELECT file, line_start, json_extract(attrs, '$.unclear_clock') FROM nodes "
                    "WHERE kind = ? AND json_extract(attrs, '$.unclear_clock') IS NOT NULL "
                    "ORDER BY file, line_start, id",
                    (NodeKind.PROCESS.value,),
                )
            ]

    def load_units_for(self, paths: set[str]) -> dict[str, StoredUnit]:
        """Full stored units (incl. the ``ir`` blob) for just *paths* — the
        dirty/affected units the bounded re-link actually decodes (#119)."""
        out: dict[str, StoredUnit] = {}
        with self._connect() as conn:
            self._check_version(conn)
            for chunk in _chunked(set(paths)):
                placeholders = ", ".join("?" for _ in chunk)
                for path, ir, events, included, deps in conn.execute(
                    f"SELECT path, ir, macro_events, included, macro_deps FROM file_irs "
                    f"WHERE path IN ({placeholders})",
                    tuple(chunk),
                ):
                    out[path] = StoredUnit(
                        ir=ir, macro_events=events, included=included, macro_deps=deps
                    )
        return out

    def load_discrepancies(self) -> list[Discrepancy]:
        """The M7 enrichment findings (empty for a non-enriched build)."""
        with self._connect() as conn:
            self._check_version(conn)
            return [
                Discrepancy(
                    kind=row[0],
                    backend=row[1],
                    detail=row[2],
                    node_id=row[3],
                    src=row[4],
                    dst=row[5],
                    heuristic=row[6],
                    elaborated=row[7],
                )
                for row in conn.execute(
                    "SELECT kind, backend, detail, node_id, src, dst, heuristic, elaborated "
                    "FROM discrepancies"
                )
            ]

    def load_ref_index(self) -> list[RefRecord]:
        """All persisted pass-2 reference records (incremental-link reverse index)."""
        with self._connect() as conn:
            self._check_version(conn)
            return [
                RefRecord(
                    file=row[0],
                    src_id=row[1],
                    edge_kind=EdgeKind(row[2]),
                    target_name=row[3],
                    scoped=bool(row[4]),
                )
                for row in conn.execute(
                    "SELECT file, src_id, edge_kind, target_name, scoped FROM ref_index"
                )
            ]

    def load_summary(self, name: str) -> str | None:
        """The precomputed JSON payload for whole-design summary *name*, or None.

        ``None`` means the build predates summaries (or did not compute this
        one), so the reader falls back to computing it from the full graph.
        """
        with self._connect() as conn:
            self._check_version(conn)
            row = conn.execute("SELECT payload FROM summaries WHERE name = ?", (name,)).fetchone()
            return row[0] if row else None

    def has_outdated_ports(self, reading: str | None) -> bool:
        """Whether a database whose ports were read as *reading* (the meta key
        ``port_declarations``, ``None`` before #450) may hold a Verilog port
        that a parse now reads differently.

        Up to #482 that is a port without a type (before #450 no non-ANSI port
        had one; before #482 neither had ``q`` of an ANSI ``output reg [7:0] y,
        q``) or with a type but no direction of its own (``logic q``, which
        may have that of a skipped branch's port, #488), or one with a SIGNAL
        of the same name. A non-ANSI port still reads so: a false alarm that
        costs one rebuild. From #482 to #488 (``"inherited"``) a continued port
        looks like one that is spelled out, so any port may be."""
        directions = " AND ".join(
            f"json_extract(attrs, '$.type_text') || ' ' NOT GLOB '{direction}[^A-Za-z0-9_$]*'"
            for direction in ("input", "output", "inout", "ref")
        )
        outdated = f"json_extract(attrs, '$.type_text') IS NULL OR ({directions})"
        if reading == "inherited":
            outdated = "1"
        with self._connect() as conn:
            self._check_version(conn)
            row = conn.execute(
                "SELECT 1 FROM nodes WHERE kind IN (?, ?) AND language IN (?, ?) "
                "AND json_extract(attrs, '$.unresolved') IS NULL "
                "GROUP BY file, qualified_name HAVING COUNT(DISTINCT kind) = 2 "
                f"OR SUM(kind = ? AND ({outdated})) > 0 LIMIT 1",
                (
                    NodeKind.PORT.value,
                    NodeKind.SIGNAL.value,
                    Language.VERILOG.value,
                    Language.SYSTEMVERILOG.value,
                    NodeKind.PORT.value,
                ),
            ).fetchone()
            return row is not None

    def has_untyped_signals(self) -> bool:
        """Whether a database built before #514 holds a SystemVerilog/Verilog
        signal declared by a type name alone (``byte_t q;``): the only SIGNAL
        with neither a data type nor a net type."""
        with self._connect() as conn:
            self._check_version(conn)
            row = conn.execute(
                "SELECT 1 FROM nodes WHERE kind = ? AND language IN (?, ?) "
                "AND json_extract(attrs, '$.type_text') IS NULL "
                "AND json_extract(attrs, '$.net_type') IS NULL "
                "AND json_extract(attrs, '$.unresolved') IS NULL "
                "AND json_extract(attrs, '$.refers_to') IS NULL LIMIT 1",
                (
                    NodeKind.SIGNAL.value,
                    Language.VERILOG.value,
                    Language.SYSTEMVERILOG.value,
                ),
            ).fetchone()
            return row is not None

    def has_conditional_positional_bindings(self) -> bool:
        """Whether a both-branches database built before #487 may bind a
        positional connection or parameter override as no build does now: it
        holds a port or parameter of a skipped branch, a positional connection
        of one, or a positional override (which did not say; a false alarm
        that costs one rebuild)."""
        with self._connect() as conn:
            self._check_version(conn)
            row = conn.execute(
                "SELECT 1 FROM nodes WHERE kind IN (?, ?) "
                "AND json_extract(attrs, '$.conditional') "
                "UNION ALL SELECT 1 FROM edges WHERE kind = ? AND confidence <= ? "
                "AND json_extract(attrs, '$.position') IS NOT NULL "
                "UNION ALL SELECT 1 FROM edges WHERE kind = ? "
                "AND json_extract(attrs, '$.position') IS NOT NULL LIMIT 1",
                (
                    NodeKind.PORT.value,
                    NodeKind.PARAMETER.value,
                    EdgeKind.CONNECTS.value,
                    CONFIDENCE_AMBIGUOUS,
                    EdgeKind.PARAMETERIZES.value,
                ),
            ).fetchone()
            return row is not None

    def has_positional_connections(self) -> bool:
        """Whether a database built before #508 may hold a Verilog connection
        list with a blank, which it did not record: some instance is connected
        by position, or has no connection in a file with a parse error (all of
        ``u(, x)`` was lost as one). Lists without a blank are false alarms
        that cost one rebuild."""
        verilog = (Language.VERILOG.value, Language.SYSTEMVERILOG.value)
        with self._connect() as conn:
            self._check_version(conn)
            row = conn.execute(
                "SELECT 1 FROM edges e JOIN nodes i ON i.id = e.src "
                "WHERE e.kind = ? AND json_extract(e.attrs, '$.position') IS NOT NULL "
                "AND i.language IN (?, ?) "
                "UNION ALL SELECT 1 FROM nodes i JOIN files f ON f.path IN (i.file, i.unit) "
                "WHERE i.kind = ? AND i.language IN (?, ?) AND f.parse_error_count > 0 "
                "AND NOT EXISTS (SELECT 1 FROM edges e WHERE e.src = i.id AND e.kind = ?) "
                "LIMIT 1",
                (
                    EdgeKind.CONNECTS.value,
                    *verilog,
                    NodeKind.INSTANCE.value,
                    *verilog,
                    EdgeKind.CONNECTS.value,
                ),
            ).fetchone()
            return row is not None

    def load_unpacked_net_types(self) -> list[tuple[str, str]]:
        """The distinct ``(type_text, unpacked_dims)`` of the ports and signals
        with an unpacked dimension (#509)."""
        with self._connect() as conn:
            self._check_version(conn)
            return [
                (str(type_text), str(dims))
                for type_text, dims in conn.execute(
                    "SELECT DISTINCT COALESCE(json_extract(attrs, '$.type_text'), ''), "
                    "json_extract(attrs, '$.unpacked_dims') FROM nodes WHERE kind IN (?, ?) "
                    "AND json_extract(attrs, '$.unpacked_dims') IS NOT NULL",
                    (NodeKind.PORT.value, NodeKind.SIGNAL.value),
                )
            ]

    def load_read_types(self) -> list[tuple[str, str]]:
        """The distinct ``(type_text, unpacked_dims)`` of the ports and signals
        a SystemVerilog/Verilog process reads (#548)."""
        with self._connect() as conn:
            self._check_version(conn)
            return [
                (str(type_text), str(dims))
                for type_text, dims in conn.execute(
                    "SELECT DISTINCT COALESCE(json_extract(n.attrs, '$.type_text'), ''), "
                    "COALESCE(json_extract(n.attrs, '$.unpacked_dims'), '') "
                    "FROM edges e JOIN nodes n ON n.id = e.dst JOIN nodes p ON p.id = e.src "
                    "WHERE e.kind = ? AND p.kind = ? AND p.language IN (?, ?)",
                    (
                        EdgeKind.READS.value,
                        NodeKind.PROCESS.value,
                        Language.VERILOG.value,
                        Language.SYSTEMVERILOG.value,
                    ),
                )
            ]

    def has_false_path_objects(self) -> bool:
        """Whether some ``set_false_path`` names a net, pin, port or cell, not
        clocks only (#517), or has an object with a path, which may be a pin of
        a black-box cell: that one has no edge (#516)."""
        with self._connect() as conn:
            self._check_version(conn)
            row = conn.execute(
                "SELECT 1 FROM edges e JOIN nodes c ON c.id = e.src JOIN nodes o ON o.id = e.dst "
                "WHERE e.kind = ? AND o.kind != ? "
                "AND json_extract(c.attrs, '$.set_type') = 'false_path' LIMIT 1",
                (EdgeKind.CONSTRAINS.value, NodeKind.CLOCK.value),
            ).fetchone()
            if row is None:
                row = conn.execute(
                    'SELECT 1 FROM nodes c, json_each(\'["from", "through", "to"]\') role '
                    "WHERE c.kind = ? AND json_extract(c.attrs, '$.set_type') = 'false_path' "
                    "AND (json_extract(c.attrs, '$.' || role.value) LIKE '%/%' "
                    "OR json_extract(c.attrs, '$.' || role.value) LIKE '%:%') LIMIT 1",
                    (NodeKind.TIMING_CONSTRAINT.value,),
                ).fetchone()
            return row is not None

    def has_clock_groups(self) -> bool:
        """Whether the design has a ``set_clock_groups`` (#531)."""
        with self._connect() as conn:
            self._check_version(conn)
            row = conn.execute(
                "SELECT 1 FROM nodes WHERE kind = ? "
                "AND json_extract(attrs, '$.set_type') = 'clock_groups' LIMIT 1",
                (NodeKind.TIMING_CONSTRAINT.value,),
            ).fetchone()
            return row is not None

    def has_clock_objects(self, key: str = "objects") -> bool:
        """Whether some SDC clock has an object of its own that no net is bound
        to, or that has an instance path (#532): the others define the clock. Or
        a ``-source`` object, with *key* ``"sources"`` (#533)."""
        with self._connect() as conn:
            self._check_version(conn)
            row = conn.execute(
                "SELECT 1 FROM nodes n, json_each(n.attrs, '$.' || ?) o WHERE n.kind = ? "
                "AND (o.value LIKE '%/%' OR NOT EXISTS (SELECT 1 FROM edges e "
                "WHERE e.src = n.id AND e.kind = ? "
                "AND json_extract(e.attrs, '$.pattern') = o.value "
                "AND json_extract(e.attrs, '$.via') IS NULL)) LIMIT 1",
                (key, NodeKind.CLOCK.value, EdgeKind.CONSTRAINS.value),
            ).fetchone()
            return row is not None

    def load_clock_sources(self) -> list[tuple[str, str]]:
        """``(SDC file, pattern)`` of each ``-source`` object (#533)."""
        with self._connect() as conn:
            self._check_version(conn)
            return [
                (str(unit), str(pattern))
                for unit, pattern in conn.execute(
                    "SELECT DISTINCT n.file, o.value FROM nodes n JOIN file_irs f "
                    "ON f.path = n.file, json_each(n.attrs, '$.sources') o WHERE n.kind = ? "
                    "ORDER BY n.file, o.value",
                    (NodeKind.CLOCK.value,),
                )
            ]

    def load_units_with_virtual_clocks(self) -> list[str]:
        """The SDC files with a clock that has no object (#532)."""
        with self._connect() as conn:
            self._check_version(conn)
            return [
                unit
                for (unit,) in conn.execute(
                    "SELECT DISTINCT n.file FROM nodes n JOIN file_irs f ON f.path = n.file "
                    "WHERE n.kind = ? AND json_extract(n.attrs, '$.virtual') ORDER BY n.file",
                    (NodeKind.CLOCK.value,),
                )
            ]

    def has_bare_net_objects(self) -> bool:
        """Whether some object of an SDC clock, ``set_false_path`` or
        ``set_case_analysis`` other than a ``get_ports`` one names a net without
        an instance chain (#582)."""
        with self._connect() as conn:
            self._check_version(conn)
            row = conn.execute(
                "SELECT 1 FROM edges e JOIN nodes c ON c.id = e.src JOIN nodes o ON o.id = e.dst "
                "WHERE e.kind = ? AND o.kind IN (?, ?) "
                "AND json_extract(e.attrs, '$.query') != 'ports' "
                "AND COALESCE(json_array_length(e.attrs, '$.via'), 0) = 0 AND (c.kind = ? "
                "OR json_extract(c.attrs, '$.set_type') IN ('false_path', 'case_analysis')) "
                "LIMIT 1",
                (
                    EdgeKind.CONSTRAINS.value,
                    NodeKind.PORT.value,
                    NodeKind.SIGNAL.value,
                    NodeKind.CLOCK.value,
                ),
            ).fetchone()
            return row is not None

    def has_clock_paths(self) -> bool:
        """Whether some SDC clock's object, or its ``-source``, may be a
        hierarchical name: one with a path, or bound through instances
        (``u_a_q``) (#521)."""
        with self._connect() as conn:
            self._check_version(conn)
            row = conn.execute(
                "SELECT 1 FROM nodes WHERE kind = ? AND ("
                "json_extract(attrs, '$.objects') LIKE '%/%' "
                "OR json_extract(attrs, '$.objects') LIKE '%:%' "
                "OR json_extract(attrs, '$.sources') LIKE '%/%' "
                "OR json_extract(attrs, '$.sources') LIKE '%:%') "
                "UNION ALL SELECT 1 FROM edges e JOIN nodes c ON c.id = e.src "
                "WHERE e.kind = ? AND c.kind = ? "
                "AND json_extract(e.attrs, '$.via') IS NOT NULL LIMIT 1",
                (NodeKind.CLOCK.value, EdgeKind.CONSTRAINS.value, NodeKind.CLOCK.value),
            ).fetchone()
            return row is not None

    def has_object_paths(self) -> bool:
        """Whether some object of an SDC clock, ``set_false_path`` or
        ``set_case_analysis`` may be a hierarchical name: one with a path, or bound
        through instances (``u_a_q``) (#647)."""
        if self.has_clock_paths():
            return True
        with self._connect() as conn:
            self._check_version(conn)
            row = conn.execute(
                'SELECT 1 FROM nodes c, json_each(\'["from", "through", "to"]\') role '
                "WHERE c.kind = ? "
                "AND json_extract(c.attrs, '$.set_type') IN ('false_path', 'case_analysis') "
                "AND (json_extract(c.attrs, '$.' || role.value) LIKE '%/%' "
                "OR json_extract(c.attrs, '$.' || role.value) LIKE '%:%') "
                "UNION ALL SELECT 1 FROM edges e JOIN nodes c ON c.id = e.src "
                "WHERE e.kind = ? AND c.kind = ? "
                "AND json_extract(c.attrs, '$.set_type') IN ('false_path', 'case_analysis') "
                "AND json_extract(e.attrs, '$.via') IS NOT NULL LIMIT 1",
                (
                    NodeKind.TIMING_CONSTRAINT.value,
                    EdgeKind.CONSTRAINS.value,
                    NodeKind.TIMING_CONSTRAINT.value,
                ),
            ).fetchone()
            return row is not None

    def has_false_path_pins(self) -> bool:
        """Whether some ``set_false_path`` object names a port by
        ``get_pins``: a pin of a hierarchical instance (#515)."""
        with self._connect() as conn:
            self._check_version(conn)
            row = conn.execute(
                "SELECT 1 FROM edges e JOIN nodes c ON c.id = e.src JOIN nodes p ON p.id = e.dst "
                "WHERE e.kind = ? AND p.kind = ? AND json_extract(e.attrs, '$.query') = 'pins' "
                "AND json_extract(c.attrs, '$.set_type') = 'false_path' LIMIT 1",
                (EdgeKind.CONSTRAINS.value, NodeKind.PORT.value),
            ).fetchone()
            return row is not None

    def has_extended_vhdl_names(self) -> bool:
        """Whether a database built before #436 may hold a VHDL extended
        identifier (``\\N\\``), which it stores in lower case: some VHDL node,
        or stub a VHDL file may refer to, with a backslash in its name or
        attrs, or a map, configuration or use clause with one. An SV escaped
        name in a mixed design is a false alarm that costs one rebuild."""
        # In the JSON of attrs a backslash is written twice.
        with self._connect() as conn:
            self._check_version(conn)
            vhdl = Language.VHDL.value
            row = conn.execute(
                "SELECT EXISTS (SELECT 1 FROM nodes WHERE language = ?) AND ("
                "EXISTS (SELECT 1 FROM nodes WHERE (language = ? "
                "OR json_extract(attrs, '$.unresolved')) "
                "AND (instr(name, char(92)) OR instr(attrs, char(92, 92)))) "
                "OR EXISTS (SELECT 1 FROM edges WHERE kind IN (?, ?, ?, ?) "
                "AND instr(attrs, char(92, 92))))",
                (
                    vhdl,
                    vhdl,
                    EdgeKind.CONNECTS.value,
                    EdgeKind.PARAMETERIZES.value,
                    EdgeKind.BINDS.value,
                    EdgeKind.USES_PACKAGE.value,
                ),
            ).fetchone()
            return bool(row[0])

    def has_conditional_subroutines(self) -> bool:
        """Whether some stored unit declares a SystemVerilog/Verilog task or
        function and some unit tests a macro: one that an earlier unit may set
        (``tested``), or one that a unit sets itself (its events) (#510)."""
        with self._connect() as conn:
            self._check_version(conn)
            row = conn.execute(
                "SELECT 1 WHERE EXISTS (SELECT 1 FROM nodes "
                "WHERE kind IN (?, ?) AND language IN (?, ?)) "
                "AND EXISTS (SELECT 1 FROM file_irs WHERE macro_events != '[]' "
                "OR json_extract(macro_deps, '$.tested') != '{}')",
                (
                    NodeKind.TASK.value,
                    NodeKind.FUNCTION.value,
                    Language.VERILOG.value,
                    Language.SYSTEMVERILOG.value,
                ),
            ).fetchone()
            return row is not None

    def has_macro_events(self, skipped: bool = False) -> bool:
        """Whether any stored unit defines or undefines a macro, or, with
        *skipped*, does so in a branch a compile without defines skips (#511;
        recorded since #493)."""
        with self._connect() as conn:
            self._check_version(conn)
            where = "macro_events != '[]'"
            if skipped:
                where = (
                    "EXISTS (SELECT 1 FROM json_each(macro_events) "
                    "WHERE json_extract(value, '$.skipped'))"
                )
            row = conn.execute(f"SELECT 1 FROM file_irs WHERE {where} LIMIT 1")
            return row.fetchone() is not None

    def set_meta(self, key: str, value: str) -> None:
        """Upsert a single ``meta`` key/value — e.g. post-build telemetry written
        after persist (``build_stats``). A small in-place write to the live (WAL)
        database; readers tolerate the key's absence on older DBs."""
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))
            conn.commit()
        finally:
            conn.close()

    def delete_meta(self, key: str) -> None:
        """Remove one ``meta`` key (absent is fine)."""
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute("DELETE FROM meta WHERE key = ?", (key,))
            conn.commit()
        finally:
            conn.close()

    def save_summaries(self, summaries: dict[str, str], summary_inputs: str | None = None) -> None:
        """Replace the whole-design ``summaries`` table in one small transaction.

        Used by the bounded-link path (#119), which writes the node/edge/ref
        delta first (leaving summaries untouched) and then recomputes the
        summaries from the updated database via the SQL-native scans.
        *summary_inputs* is what they were computed from besides the rows
        (:data:`SUMMARY_INPUTS_META`); without it no ``update`` keeps them."""
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute("DELETE FROM summaries")
            conn.executemany(
                "INSERT INTO summaries (name, payload) VALUES (?, ?)", list(summaries.items())
            )
            if summary_inputs is None:
                conn.execute("DELETE FROM meta WHERE key = ?", (SUMMARY_INPUTS_META,))
            else:
                self._end_refresh(conn, summary_inputs)
            conn.commit()
        finally:
            conn.close()

    def replace_test_covers(self, edges: list[Edge]) -> None:
        """Replace every TEST_COVERS edge with *edges* in one transaction.

        The bounded re-link's partial graph can't run ``derive_test_covers``
        (which is whole-graph), so the bounded ``update`` path re-derives the full
        set out-of-core (``summaries.test_covers_sql``) and reconciles it here.
        A full replace is byte-identical — the equivalence gate compares the
        *set* of loaded edges — and bounded by the small TEST_COVERS count.

        Only the *derived* set is replaced: cocotb tests and SLN scenarios emit
        TEST_COVERS through ordinary ref resolution (``attrs.cocotb`` /
        ``attrs.sln``), which the incremental linker re-resolves itself (#90)."""
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute(
                "DELETE FROM edges WHERE kind = ? "
                "AND json_extract(attrs, '$.cocotb') IS NULL "
                "AND json_extract(attrs, '$.sln') IS NULL",
                (EdgeKind.TEST_COVERS.value,),
            )
            conn.executemany(
                "INSERT INTO edges VALUES (?, ?, ?, ?, ?, ?)",
                [
                    _edge_row(
                        e.src, e.dst, {"kind": e.kind, "confidence": e.confidence, "attrs": e.attrs}
                    )
                    for e in edges
                ],
            )
            conn.commit()
        finally:
            conn.close()

    def apply_edge_updates(self, updates: list[tuple[int, float, str]]) -> None:
        """Rewrite ``(rowid, confidence, attrs JSON)`` of existing edges in one
        transaction — the bounded path's SDC clock-evidence upgrade (#90)."""
        if not updates:
            return
        conn = sqlite3.connect(self.db_path)
        try:
            conn.executemany(
                "UPDATE edges SET confidence = ?, attrs = ? WHERE rowid = ?",
                [(conf, attrs, rowid) for rowid, conf, attrs in updates],
            )
            conn.commit()
        finally:
            conn.close()

    def load_script_dependent_srcs(self, clock_evidence: str) -> set[tuple[str, str]]:
        """Srcs of the stored edges a script-aware incremental link must re-resolve
        (#90), in one scan: every ``GENERATED_FROM`` src (the generated file, the
        edge being emitted reversed) and every CLOCKED_BY src an SDC
        ``create_clock`` upgraded (``attrs.evidence == clock_evidence``), whose
        un-upgraded confidence only a re-resolve can recover. Returns
        ``(src, owning file)`` pairs (``''`` for a fileless stub)."""
        with self._connect() as conn:
            self._check_version(conn)
            return {
                (src, file)
                for src, file in conn.execute(
                    "SELECT DISTINCT e.src, n.file FROM edges e JOIN nodes n ON n.id = e.src "
                    "WHERE e.kind = ? "
                    "OR (e.kind = ? AND json_extract(e.attrs, '$.evidence') = ?)",
                    (EdgeKind.GENERATED_FROM.value, EdgeKind.CLOCKED_BY.value, clock_evidence),
                )
            }

    def graph_counts(self) -> tuple[int, int, int]:
        """``(nodes, edges, unresolved_nodes)`` from the live DB without loading
        the graph — for build-report counts on the bounded-link path."""
        with self._connect() as conn:
            self._check_version(conn)
            nodes = conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
            edges = conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
            unresolved = conn.execute(
                "SELECT COUNT(*) FROM nodes WHERE json_extract(attrs, '$.unresolved') = 1"
            ).fetchone()[0]
            return int(nodes), int(edges), int(unresolved)

    def load(self) -> tuple[nx.MultiDiGraph, list[FileMeta], dict[str, str]]:
        """Load (graph, file metadata, meta key/values) from the database."""
        with self._connect() as conn:
            meta = self._check_version(conn)
            files = [_file_meta(row) for row in conn.execute("SELECT * FROM files")]
            graph = nx.MultiDiGraph()
            for row in conn.execute(f"SELECT {NODE_COLUMNS}, {UNIT_COLUMN} FROM nodes"):
                add_node_row_with_unit(graph, row)
            for row in conn.execute(f"SELECT {EDGE_COLUMNS}, {UNIT_COLUMN} FROM edges"):
                add_edge_row_with_unit(graph, row)
            return graph, files, meta


def _apply_delta(
    conn: sqlite3.Connection,
    graph: nx.MultiDiGraph,
    files: list[FileMeta],
    root: Path,
    units: dict[str, StoredUnit] | None,
    options_hash: str,
    discrepancies: list[Discrepancy] | None,
    ref_records: list[RefRecord] | None = None,
    summaries: dict[str, str] | None = None,
    touched_files: set[str] | None = None,
    affected_srcs: set[str] | None = None,
    summary_inputs: str | None = None,
) -> dict[str, int]:
    """UPSERT/delete only the rows that differ from what is stored.

    Runs inside the caller's open transaction. Returns write-volume stats.

    When *touched_files* and *affected_srcs* are given (the incremental-link
    path), the diff is *scoped* to the dirty closure — only those files' rows
    and the re-resolved clean refs are read and reconciled, never the whole
    nodes/edges tables. Otherwise the full tables are diffed (correct for any
    graph, including a full re-link fallback).
    """
    units = units or {}
    discrepancies = discrepancies or []
    ref_records = ref_records or []
    # NOTE: summaries is left as-is here — ``None`` means "do not touch the
    # summaries table" (the bounded-link path refreshes them via SQL after the
    # delta write), while ``{}`` means "clear it". _refresh_small_tables honors
    # the distinction.

    if touched_files is not None and affected_srcs is not None:
        return _apply_delta_scoped(
            conn,
            graph,
            files,
            root,
            units,
            options_hash,
            discrepancies,
            ref_records,
            summaries,
            touched_files,
            affected_srcs,
            summary_inputs,
        )

    # -- nodes (PK id): UPSERT changed rows, delete vanished ids ---------------
    stored_nodes = {row[0]: row for row in conn.execute("SELECT * FROM nodes")}
    new_nodes = {node_id: _node_row(node_id, data) for node_id, data in graph.nodes(data=True)}
    node_upserts = [row for node_id, row in new_nodes.items() if stored_nodes.get(node_id) != row]
    node_deletes = [(node_id,) for node_id in stored_nodes if node_id not in new_nodes]
    conn.executemany(
        "INSERT OR REPLACE INTO nodes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", node_upserts
    )
    conn.executemany("DELETE FROM nodes WHERE id = ?", node_deletes)

    # -- edges (no PK; a multiset grouped by src) -----------------------------
    # Edges carry no key, so the unit of replacement is "all edges from one
    # src". For each src whose edge multiset differs (including a src whose
    # edges only changed because a *target* in an unchanged file was removed/
    # re-resolved) we delete and re-insert just that src's rows. Counter, not
    # set: a MultiDiGraph may hold identical parallel edges.
    stored_edges: defaultdict[str, Counter[tuple[object, ...]]] = defaultdict(Counter)
    for row in conn.execute("SELECT src, dst, kind, confidence, attrs, unit FROM edges"):
        stored_edges[row[0]][row] += 1
    new_edges: defaultdict[str, Counter[tuple[object, ...]]] = defaultdict(Counter)
    for src, dst, data in graph.edges(data=True):
        new_edges[src][_edge_row(src, dst, data)] += 1
    edge_srcs_rewritten = 0
    for src in stored_edges.keys() | new_edges.keys():
        if stored_edges.get(src) == new_edges.get(src):
            continue
        edge_srcs_rewritten += 1
        conn.execute("DELETE FROM edges WHERE src = ?", (src,))
        rows = [row for row, count in new_edges.get(src, Counter()).items() for _ in range(count)]
        conn.executemany("INSERT INTO edges VALUES (?, ?, ?, ?, ?, ?)", rows)

    # -- files / file_irs (PK path): UPSERT changed, delete removed -----------
    # A removed source file leaves no FileMeta and no unit, so its rows in both
    # tables are deleted here; a stale files row would carry a stale
    # content_hash that the next scan_changes would miss.
    _upsert_by_path(
        conn, "files", "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", {f.path: _file_row(f) for f in files}
    )
    _upsert_by_path(
        conn,
        "file_irs",
        "VALUES (?, ?, ?, ?, ?)",
        {path: _file_ir_row(path, unit) for path, unit in units.items()},
    )

    # -- ref_index (no PK; a multiset grouped by file) ------------------------
    # Like edges, ref rows carry no key; replace per owning unit so a one-file
    # edit rewrites only that unit's ref rows. Counter handles duplicate refs
    # (a header spliced into several units).
    stored_refs: defaultdict[str, Counter[tuple[object, ...]]] = defaultdict(Counter)
    for row in conn.execute("SELECT file, src_id, edge_kind, target_name, scoped FROM ref_index"):
        stored_refs[row[0]][row] += 1
    new_refs: defaultdict[str, Counter[tuple[object, ...]]] = defaultdict(Counter)
    for rec in ref_records:
        new_refs[rec.file][_ref_index_row(rec)] += 1
    for file in stored_refs.keys() | new_refs.keys():
        if stored_refs.get(file) == new_refs.get(file):
            continue
        conn.execute("DELETE FROM ref_index WHERE file = ?", (file,))
        rows = [row for row, count in new_refs.get(file, Counter()).items() for _ in range(count)]
        conn.executemany("INSERT INTO ref_index VALUES (?, ?, ?, ?, ?)", rows)

    # Before the summaries are written: what is stored counts (#817).
    kept = not (node_upserts or node_deletes or edge_srcs_rewritten)
    kept = kept and _derived_current(conn, summary_inputs)
    _refresh_small_tables(conn, root, options_hash, discrepancies, summaries)

    return {
        "nodes_upserted": len(node_upserts),
        "nodes_deleted": len(node_deletes),
        "edge_srcs_rewritten": edge_srcs_rewritten,
        "derived_kept": int(kept),
    }


#: SQLite caps host parameters per statement; chunk ``IN (...)`` lists under it.
_SQL_VAR_LIMIT = 900


def _chunked(items: set[str]) -> Iterator[list[str]]:
    seq = list(items)
    for start in range(0, len(seq), _SQL_VAR_LIMIT):
        yield seq[start : start + _SQL_VAR_LIMIT]


def _refresh_small_tables(
    conn: sqlite3.Connection,
    root: Path,
    options_hash: str,
    discrepancies: list[Discrepancy],
    summaries: dict[str, str] | None,
) -> None:
    """Wholesale-refresh the small tables both delta paths share.

    ``discrepancies`` and ``summaries`` are a handful of rows (enrich findings;
    the two whole-design JSON blobs), and ``meta`` is five keys — cheaper to
    rewrite than to diff. ``summaries=None`` leaves the summaries table
    untouched (the bounded-link path rewrites it via SQL after the delta write).
    """
    conn.execute("DELETE FROM discrepancies")
    conn.executemany(
        "INSERT INTO discrepancies VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [_discrepancy_row(d) for d in discrepancies],
    )
    if summaries is not None:
        conn.execute("DELETE FROM summaries")
        conn.executemany(
            "INSERT INTO summaries (name, payload) VALUES (?, ?)", list(summaries.items())
        )
    conn.executemany(
        "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", _meta_rows(root, options_hash)
    )


def _apply_delta_scoped(
    conn: sqlite3.Connection,
    graph: nx.MultiDiGraph,
    files: list[FileMeta],
    root: Path,
    units: dict[str, StoredUnit],
    options_hash: str,
    discrepancies: list[Discrepancy],
    ref_records: list[RefRecord],
    summaries: dict[str, str] | None,
    touched_files: set[str],
    affected_srcs: set[str],
    summary_inputs: str | None = None,
) -> dict[str, int]:
    """Delta write scoped to the dirty closure (incremental-link path only).

    ``link_incremental`` (#64) guarantees that the only rows which can differ
    from the stored build are: nodes a touched/removed unit produced (its
    ``unit``, #446: a node a header splices into it included) or whose file it
    is, *fileless* nodes (unresolved stubs, filelist/library) which it may add
    or drop, the edges of those nodes and of the ``affected_srcs`` clean
    references it re-resolved, and the pass-1 edges a touched unit produced.
    Every other row is byte-identical to the prior build, so this reads and
    reconciles only those — the diff cost scales with the change, not the
    design size. A node that was in scope stays in scope when another unit
    now produces it (a header's node an includer dropped and a later includer
    still splices). The loaded result is identical to a full ``save()``; the
    byte-identical-rebuild fuzz suite (``tests/test_incremental_equivalence.py``)
    pins that.

    When no node or edge differs but for the derived data the partial graph
    does not hold (:func:`_same_but_derived`), and the stored derived data is
    current for *summary_inputs*, the ``nodes`` / ``edges`` tables are left
    untouched and ``derived_kept`` is 1 (#454).
    """
    # -- nodes: scope = a touched/removed unit or file, or fileless (stubs) ---
    stored_nodes = {row[0]: row for row in _select_scoped_nodes(conn, touched_files)}
    new_nodes = {
        node_id: _node_row(node_id, data)
        for node_id, data in graph.nodes(data=True)
        if data["file"] in touched_files
        or data["file"] == ""
        or data.get("unit", "") in touched_files
        or node_id in stored_nodes
    }
    node_upserts = [row for node_id, row in new_nodes.items() if stored_nodes.get(node_id) != row]
    node_deletes = [(node_id,) for node_id in stored_nodes if node_id not in new_nodes]
    clean_affected_tc = {
        node_id: _node_row(node_id, data)
        for node_id, data in graph.nodes(data=True)
        if node_id in affected_srcs
        and node_id not in new_nodes
        # Their pass-2 flat_ambiguous attr (#372; a create_clock's, #392).
        and data["kind"] in (NodeKind.TIMING_CONSTRAINT, NodeKind.CLOCK)
    }
    if clean_affected_tc:
        stored_tc = {row[0]: row for row in _select_nodes_by_id(conn, set(clean_affected_tc))}
        node_upserts.extend(
            row for node_id, row in clean_affected_tc.items() if stored_tc.get(node_id) != row
        )

    # -- edges: scope = srcs in those nodes plus the re-resolved clean srcs ----
    # An edge's src multiset can change only if the src is in a touched/fileless
    # node (reparsed/added/removed) or is an affected clean ref (re-resolved);
    # every other src's edges are reused verbatim by link_incremental.
    candidate_srcs = set(stored_nodes) | set(new_nodes) | affected_srcs
    # The srcs of the pass-1 edges a touched unit produced, before and after
    # (#446): such an edge can join two nodes no touched unit owns.
    candidate_srcs |= set(_select_edge_srcs_by_unit(conn, touched_files))
    candidate_srcs |= {
        src for src, _, data in graph.edges(data=True) if data.get("unit", "") in touched_files
    }
    stored_edges: defaultdict[str, Counter[tuple[object, ...]]] = defaultdict(Counter)
    for row in _select_edges_by_src(conn, candidate_srcs):
        stored_edges[row[0]][row] += 1
    new_edges: defaultdict[str, Counter[tuple[object, ...]]] = defaultdict(Counter)
    for src, dst, data in graph.edges(data=True):
        if src in candidate_srcs:
            new_edges[src][_edge_row(src, dst, data)] += 1
    changed_srcs = [src for src in candidate_srcs if stored_edges.get(src) != new_edges.get(src)]
    # An undeclared net's stub comes and goes with the port it is connected to,
    # but the module that declares it may be clean (#495). Such an edge is
    # settled by its target: *graph* need not hold the module's other edges.
    stale_stub_edges, new_stub_edges = _diff_stub_edges(conn, graph, stored_nodes, candidate_srcs)

    # #454: every difference is known before the first write, so an edit that
    # changes no row can leave the rows, and all that is computed from them.
    derived_kept = (
        not node_upserts
        and not node_deletes
        and not stale_stub_edges
        and not new_stub_edges
        and all(
            _same_but_derived(stored_edges.get(src, Counter()), new_edges.get(src, Counter()))
            for src in changed_srcs
        )
        and _derived_current(conn, summary_inputs)
    )
    if derived_kept:
        changed_srcs = []

    conn.executemany(
        "INSERT OR REPLACE INTO nodes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", node_upserts
    )
    conn.executemany("DELETE FROM nodes WHERE id = ?", node_deletes)
    for src in changed_srcs:
        conn.execute("DELETE FROM edges WHERE src = ?", (src,))
        rows = [row for row, count in new_edges.get(src, Counter()).items() for _ in range(count)]
        conn.executemany("INSERT INTO edges VALUES (?, ?, ?, ?, ?, ?)", rows)
    conn.executemany(
        "DELETE FROM edges WHERE src = ? AND dst = ? AND kind = ? AND unit = ''",
        [row[:3] for row in stale_stub_edges],
    )
    conn.executemany("INSERT INTO edges VALUES (?, ?, ?, ?, ?, ?)", new_stub_edges)
    _check_endpoints(conn, {node_id for (node_id,) in node_deletes}, changed_srcs)

    # -- files / file_irs (PK path): scope = the touched/removed paths ---------
    # And every file that is left out (`exclude`, too large): nothing depends on its
    # content, so no change scan names it, but its row holds its size (#593).
    left_out = {f.path for f in files if f.skipped_reason is not None}
    _upsert_by_path_scoped(
        conn,
        "files",
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        {f.path: _file_row(f) for f in files if f.path in touched_files or f.path in left_out},
        touched_files | left_out,
    )
    _upsert_by_path_scoped(
        conn,
        "file_irs",
        "VALUES (?, ?, ?, ?, ?)",
        {path: _file_ir_row(path, unit) for path, unit in units.items() if path in touched_files},
        touched_files,
    )

    # -- ref_index (grouped by file): scope = the touched/removed files --------
    # Clean files' ref rows are regenerated identically, so only touched files
    # can differ (a removed file's rows are deleted: no new refs for it).
    stored_refs: defaultdict[str, Counter[tuple[object, ...]]] = defaultdict(Counter)
    for row in _select_refs_by_file(conn, touched_files):
        stored_refs[row[0]][row] += 1
    new_refs: defaultdict[str, Counter[tuple[object, ...]]] = defaultdict(Counter)
    for rec in ref_records:
        if rec.file in touched_files:
            new_refs[rec.file][_ref_index_row(rec)] += 1
    for file in touched_files:
        if stored_refs.get(file) == new_refs.get(file):
            continue
        conn.execute("DELETE FROM ref_index WHERE file = ?", (file,))
        rows = [row for row, count in new_refs.get(file, Counter()).items() for _ in range(count)]
        conn.executemany("INSERT INTO ref_index VALUES (?, ?, ?, ?, ?)", rows)

    _refresh_small_tables(conn, root, options_hash, discrepancies, summaries)

    return {
        "nodes_upserted": len(node_upserts),
        "nodes_deleted": len(node_deletes),
        "edge_srcs_rewritten": len(changed_srcs)
        + len({row[0] for row in (*stale_stub_edges, *new_stub_edges)}),
        "derived_kept": int(derived_kept),
        # Read volume: stored rows the scoped diff had to read. Bounded by the
        # dirty closure, not the design — scripts/bench_incremental.py asserts it.
        "nodes_scanned": len(stored_nodes),
        "edge_srcs_scanned": len(candidate_srcs),
    }


def _diff_stub_edges(
    conn: sqlite3.Connection,
    graph: nx.MultiDiGraph,
    stored_nodes: Mapping[str, tuple[Any, ...]],
    candidate_srcs: set[str],
) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    """``(stale, new)`` rows of the DECLARES edges pass 2 makes from a scope to
    the stub of an undeclared net, for the srcs the scoped write does not
    rewrite (#495). Both link paths hand over every stub and its edges."""

    def is_net(kind: str, attrs: Any) -> bool:
        return kind == NodeKind.SIGNAL.value and is_placeholder(attrs)

    stored_nets = {
        node_id
        for node_id, row in stored_nodes.items()
        if row[4] == "" and is_net(row[1], json.loads(row[8]))
    }
    stored = {
        row
        for row in _select_declares_by_dst(conn, stored_nets)
        if row[0] not in candidate_srcs and row[5] == ""
    }
    new = {
        _edge_row(src, dst, edge)
        for node_id, data in graph.nodes(data=True)
        if data["file"] == "" and is_net(data["kind"].value, data["attrs"])
        for src, dst, edge in graph.in_edges(node_id, data=True)
        if edge["kind"] is EdgeKind.DECLARES and not edge.get("unit") and src not in candidate_srcs
    }
    return sorted(stored - new), sorted(new - stored)


def _check_endpoints(
    conn: sqlite3.Connection, deleted: set[str], changed_srcs: Iterable[str]
) -> None:
    """Raise :class:`DanglingEdgeError`, so the transaction rolls back, if an edge
    points at a node that is not stored (#495): at one the write deleted, or
    from a src whose edges it wrote."""
    for column, ids in (("dst", deleted), ("src", set(changed_srcs))):
        for chunk in _chunked(ids):
            placeholders = ", ".join("?" for _ in chunk)
            row = conn.execute(
                f"SELECT src, dst, kind FROM edges WHERE {column} IN ({placeholders}) "
                "AND NOT EXISTS (SELECT 1 FROM nodes WHERE id = edges.dst) LIMIT 1",
                tuple(chunk),
            ).fetchone()
            if row is not None:
                raise DanglingEdgeError(*row)


def _put_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))


def summary_refresh_unfinished(meta: Mapping[str, str]) -> bool:
    """Whether *meta* says a summary refresh began and did not finish (#454)."""
    return meta.get(SUMMARY_INPUTS_META, "").startswith(_REFRESHING)


def update_unfinished(meta: Mapping[str, str]) -> bool:
    """Whether *meta* is of a database that an ``update`` is writing, or was cut
    off writing: its graph and its summaries may be of two designs (#446, #454)."""
    return UPDATE_PENDING_META in meta or summary_refresh_unfinished(meta)


def _derived_current(conn: sqlite3.Connection, summary_inputs: str | None) -> bool:
    """Whether the stored derived data is complete, and current for the stored
    rows and *summary_inputs* (:data:`SUMMARY_INPUTS_META`)."""
    if summary_inputs is None:
        return False
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (SUMMARY_INPUTS_META,)).fetchone()
    if row is None or row[0] != summary_inputs:
        return False
    return {name for (name,) in conn.execute("SELECT name FROM summaries")} == set(BUILDERS)


def _holds_rows(conn: sqlite3.Connection, graph: nx.MultiDiGraph) -> bool:
    """Whether the stored nodes and edges are those of *graph*."""
    count = 0
    for row in conn.execute("SELECT * FROM nodes"):
        count += 1
        if row[0] not in graph or _node_row(row[0], graph.nodes[row[0]]) != row:
            return False
    if count != graph.number_of_nodes():
        return False
    (count,) = conn.execute("SELECT COUNT(*) FROM edges").fetchone()
    if count != graph.number_of_edges():
        return False
    edges = Counter(_edge_row(src, dst, data) for src, dst, data in graph.edges(data=True))
    for row in conn.execute("SELECT src, dst, kind, confidence, attrs, unit FROM edges"):
        if not edges[row]:
            return False
        edges[row] -= 1
    return True


def _same_but_derived(stored: Counter[tuple[Any, ...]], new: Counter[tuple[Any, ...]]) -> bool:
    """Whether one src's *new* edges are its *stored* ones, but for what the
    design-wide steps after the write add (#454): the derived TEST_COVERS
    edges (``replace_test_covers``), and the SDC upgrade of a CLOCKED_BY edge
    (``apply_edge_updates``), which the bounded link re-resolves un-upgraded on
    every update.

    An upgraded edge matches only the un-upgraded row the upgrade turns into
    exactly it. Which edges are upgraded and which tests cover what is
    computed from the other rows alone, so when every src matches (and no node
    changed) running those steps again would store these very rows."""
    old = Counter({row: n for row, n in stored.items() if not _is_derived_cover(row)})
    now = Counter({row: n for row, n in new.items() if not _is_derived_cover(row)})
    upgraded: Counter[tuple[Any, ...]] = Counter()
    for row, count in (now - old).items():
        src, dst, kind, confidence, attrs, unit = row
        if kind == EdgeKind.CLOCKED_BY.value and confidence < CONFIDENCE_RESOLVED:
            row = (src, dst, kind, CONFIDENCE_RESOLVED, sdc_upgraded_attrs(attrs), unit)
        upgraded[row] += count
    return upgraded == old - now


def _is_derived_cover(row: tuple[Any, ...]) -> bool:
    """Whether an ``edges`` row is one ``replace_test_covers`` replaces."""
    if row[2] != EdgeKind.TEST_COVERS.value:
        return False
    attrs = json.loads(row[4])
    return attrs.get("cocotb") is None and attrs.get("sln") is None


def _select_scoped_nodes(conn: sqlite3.Connection, files: set[str]) -> Iterator[tuple[Any, ...]]:
    """Stored ``nodes`` rows whose unit or file is in *files*, plus all
    fileless nodes (a row may come twice; callers key by id).

    Fileless nodes (``file = ''``) — unresolved stubs and filelist/library nodes
    — are the ones the linker creates/drops without a source file, so they must
    be reconciled on every incremental write. The unit (#446) selects the nodes
    a header spliced into a touched unit, whose ``file`` is the header."""
    for chunk in _chunked(files):
        placeholders = ", ".join("?" for _ in chunk)
        yield from conn.execute(f"SELECT * FROM nodes WHERE file IN ({placeholders})", tuple(chunk))
        yield from conn.execute(f"SELECT * FROM nodes WHERE unit IN ({placeholders})", tuple(chunk))
    yield from conn.execute("SELECT * FROM nodes WHERE file = ''")


def _select_edge_srcs_by_unit(conn: sqlite3.Connection, units: set[str]) -> Iterator[str]:
    """The srcs of the stored pass-1 edges a unit in *units* produced (#446)."""
    for chunk in _chunked(units):
        placeholders = ", ".join("?" for _ in chunk)
        for (src,) in conn.execute(
            f"SELECT DISTINCT src FROM edges WHERE unit IN ({placeholders})", tuple(chunk)
        ):
            yield src


def _select_nodes_by_id(conn: sqlite3.Connection, ids: set[str]) -> Iterator[tuple[Any, ...]]:
    """Stored ``nodes`` rows whose ``id`` is in *ids* (PK lookup)."""
    for chunk in _chunked(ids):
        placeholders = ", ".join("?" for _ in chunk)
        yield from conn.execute(f"SELECT * FROM nodes WHERE id IN ({placeholders})", tuple(chunk))


def _select_edges_by_src(conn: sqlite3.Connection, srcs: set[str]) -> Iterator[tuple[Any, ...]]:
    """Stored ``edges`` rows whose ``src`` is in *srcs* (uses ``idx_edges_src``)."""
    for chunk in _chunked(srcs):
        placeholders = ", ".join("?" for _ in chunk)
        yield from conn.execute(
            f"SELECT src, dst, kind, confidence, attrs, unit FROM edges "
            f"WHERE src IN ({placeholders})",
            tuple(chunk),
        )


def _select_declares_by_dst(conn: sqlite3.Connection, dsts: set[str]) -> Iterator[tuple[Any, ...]]:
    """Stored DECLARES rows whose ``dst`` is in *dsts* (uses ``idx_edges_dst``)."""
    for chunk in _chunked(dsts):
        placeholders = ", ".join("?" for _ in chunk)
        yield from conn.execute(
            f"SELECT src, dst, kind, confidence, attrs, unit FROM edges "
            f"WHERE dst IN ({placeholders}) AND kind = ?",
            (*chunk, EdgeKind.DECLARES.value),
        )


def _select_refs_by_file(conn: sqlite3.Connection, files: set[str]) -> Iterator[tuple[Any, ...]]:
    """Stored ``ref_index`` rows owned by a file in *files* (``idx_ref_index_file``)."""
    for chunk in _chunked(files):
        placeholders = ", ".join("?" for _ in chunk)
        yield from conn.execute(
            f"SELECT file, src_id, edge_kind, target_name, scoped FROM ref_index "
            f"WHERE file IN ({placeholders})",
            tuple(chunk),
        )


def _upsert_by_path_scoped(
    conn: sqlite3.Connection,
    table: str,
    values_clause: str,
    new_rows: dict[str, tuple[object, ...]],
    scope_paths: set[str],
) -> None:
    """:func:`_upsert_by_path` restricted to *scope_paths*.

    Stored rows are read only for the scoped paths, and deletes are confined to
    them too — a path outside the scope was not touched, so its row is unchanged.
    """
    stored: dict[str, tuple[object, ...]] = {}
    for chunk in _chunked(scope_paths):
        placeholders = ", ".join("?" for _ in chunk)
        for row in conn.execute(
            f"SELECT * FROM {table} WHERE path IN ({placeholders})", tuple(chunk)
        ):
            stored[row[0]] = row
    conn.executemany(
        f"INSERT OR REPLACE INTO {table} {values_clause}",
        [row for path, row in new_rows.items() if stored.get(path) != row],
    )
    conn.executemany(
        f"DELETE FROM {table} WHERE path = ?",
        [(path,) for path in stored if path not in new_rows],
    )


def _upsert_by_path(
    conn: sqlite3.Connection,
    table: str,
    values_clause: str,
    new_rows: dict[str, tuple[object, ...]],
) -> None:
    """UPSERT path-keyed rows that changed and delete paths no longer present."""
    stored = {row[0]: row for row in conn.execute(f"SELECT * FROM {table}")}
    conn.executemany(
        f"INSERT OR REPLACE INTO {table} {values_clause}",
        [row for path, row in new_rows.items() if stored.get(path) != row],
    )
    conn.executemany(
        f"DELETE FROM {table} WHERE path = ?",
        [(path,) for path in stored if path not in new_rows],
    )


def _unlink_db(db_path: Path) -> None:
    """Remove a database file and its WAL sidecars, ignoring absence."""
    for suffix in ("", "-wal", "-shm"):
        with contextlib.suppress(OSError):
            db_path.with_name(db_path.name + suffix).unlink(missing_ok=True)


def _replace_into_place(tmp_path: Path, db_path: Path) -> None:
    """``os.replace`` with retries.

    Atomic and lock-free on POSIX; on Windows the swap fails with
    ``PermissionError`` while a reader briefly holds the destination open,
    so back off and retry (~6 s total) before giving up.
    """
    delay = 0.05
    for _ in range(7):
        try:
            os.replace(tmp_path, db_path)
            return
        except PermissionError:
            time.sleep(delay)
            delay *= 2
    os.replace(tmp_path, db_path)
