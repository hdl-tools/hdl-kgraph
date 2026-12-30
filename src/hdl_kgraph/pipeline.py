"""Build pipeline: discover -> pass 0 (preprocess) -> pass 1 (parse) -> pass 2
(link) -> persist.

Keeps the CLI thin and gives later milestones (M6 MCP server) a reusable
entry point.

Pass 0 (M2) runs *serially in compile order* — filelist order, or sorted
discovery order — threading one :class:`MacroTable` through all files the
way simulators carry ``+define+`` and earlier-file defines forward. Pass 1
parses each already-expanded unit independently, so large builds fan parse
work out to a process pool (``--jobs``); results merge back in discovery
order, keeping the linked graph identical to a serial build.

A compilation unit whose content was already spliced into an earlier unit
via ``\\`include`` is skipped (``skipped_reason="included"``) instead of
being parsed a second time without its including context. In discovery
order (no filelist) every file another discovered file includes is moved
after the files nobody includes (:func:`_include_order`, #443), so a header
is parsed in its includer and not standalone, whichever way it sorts; a
header no unit consumes still parses standalone. With a filelist, a header
listed *before* its includer still parses standalone, exactly like a
simulator compiling it as its own unit.

M4 — incremental updates: every standalone unit's pass-1 IR (plus its
macro-event log and spliced-header list) is persisted at build time, and
:func:`run_update` re-parses only changed/added/removed files and their
include/macro dependents (:mod:`hdl_kgraph.incremental`). Unchanged units
are re-linked from their stored IR, replaying their macro events into the
shared table at their position in compile order. Each unit gets its own
:class:`PreprocEmitter`, so stored IRs are self-contained — the linker
dedupes the resulting cross-IR repeats by first occurrence. A change to the
effective build inputs (defines, incdirs, filelist sets, library map — the
``options_hash``) falls back to a full rebuild, which also covers "a changed
``.f`` define or incdir dirties all files in that filelist".
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import os
import posixpath
import re
import sqlite3
import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping, Sequence, Set
from concurrent.futures import Future, ProcessPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import Any

import networkx as nx

from hdl_kgraph import __version__
from hdl_kgraph.config import DEFAULT_ASYNC_GROUPS, DEFAULT_RESET_READS, BuildOptions
from hdl_kgraph.discovery import (
    DEFAULT_MAX_FILE_SIZE_KB,
    DiscoveredFile,
    discover,
    discover_from_paths,
    glob_sources,
    source_dirs,
)
from hdl_kgraph.enrich import (
    EnrichmentInput,
    available_backends,
    run_enrichment,
    summarize_enrichment,
)
from hdl_kgraph.enrich.base import Discrepancy
from hdl_kgraph.graph import primitives
from hdl_kgraph.graph.bounded_link import (
    changed_target_names_bounded,
    link_incremental_bounded,
    plan_bounded,
)
from hdl_kgraph.graph.builder import (
    RefRecord,
    canonical_file_target,
    link_graph,
    link_incremental,
)
from hdl_kgraph.graph.clocks import (
    REGISTER_SOURCE_PINS,
    SDC_CLOCK_EVIDENCE,
    apply_sdc_clock_evidence,
    register_pin,
)
from hdl_kgraph.graph.header_copies import (
    MODULE_KINDS,
    StoredCopies,
    header_copy_ids,
    shared_header_warnings,
    split_header_copies,
    stale_units,
    stored_ids,
    stored_modules,
)
from hdl_kgraph.graph.hier_names import NamesElsewhere
from hdl_kgraph.graph.param_arrays import reparameterized_arrays
from hdl_kgraph.graph.summary import build_summaries
from hdl_kgraph.graph.synchronizers import many_elements, multi_bit
from hdl_kgraph.ids import file_node_id, is_header_copy, library_node_id
from hdl_kgraph.incremental import (
    SCRIPT_LANGUAGES,
    ChangeSet,
    affected_clean_refs,
    always_live_srcs,
    bus_ports_edited,
    changed_target_names,
    diff_hashes,
    dirty_closure,
    incremental_link_safe,
    named_units_edited,
    newly_resolvable_includes,
    package_constants_edited,
    package_nets_edited,
    shared_ref_srcs,
    stub_modules_instantiated,
)
from hdl_kgraph.parser import clock_macros, cut_statements, fallback, reparse
from hdl_kgraph.parser.base import FileIR
from hdl_kgraph.parser.c import CParser, CppParser
from hdl_kgraph.parser.filelist import (
    Filelist,
    filelist_irs,
    flattened_defines,
    flattened_files,
    flattened_incdirs,
    flattened_warnings,
    parse_filelist,
)
from hdl_kgraph.parser.package_tasks import (
    CALL_PATH_SEP,
    CALLED_KINDS,
    CALLER_KINDS,
    PackageTask,
    has_facts,
    task_key,
)
from hdl_kgraph.parser.perl import PerlParser
from hdl_kgraph.parser.preprocessor import (
    Conditional,
    IncludeEvent,
    LineOrigin,
    MacroTable,
    PreprocEmitter,
    PreprocessedFile,
    Preprocessor,
    header_hash,
)
from hdl_kgraph.parser.python import PythonParser
from hdl_kgraph.parser.sln import SlnParser
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.parser.tcl import (
    SCRIPT_SUFFIXES,
    UPF_SUFFIXES,
    SdcParser,
    TclScriptParser,
    UpfParser,
)
from hdl_kgraph.parser.vhdl import DEFAULT_LIBRARY, VhdlParser
from hdl_kgraph.schema import Edge, EdgeKind, Language, Node, NodeKind
from hdl_kgraph.storage import ir_codec, summaries
from hdl_kgraph.storage.sqlite_store import (
    NOT_WAL_REASON,
    UPDATE_PENDING_META,
    DanglingEdgeError,
    DatabaseUnreadableError,
    FileMeta,
    PartialGraphError,
    SchemaVersionError,
    SqliteStore,
    StoredUnit,
    update_unfinished,
)

DB_DIRNAME = ".hdl-kgraph"
DB_FILENAME = "graph.db"

#: Auto job count: ``min(os.cpu_count(), this)`` — parsing saturates well
#: before the IPC overhead of more workers pays off.
DEFAULT_JOBS_CAP = 8
#: Auto mode stays serial below this many fresh-parse candidates: spawning
#: a pool costs more than it saves on small builds and incremental updates.
MIN_PARALLEL_FILES = 64
#: ... and below this much total candidate source text: parse time tracks
#: bytes, and for many tiny files per-task IPC outweighs the parallel parse.
MIN_PARALLEL_KB = 2048

#: Stage-progress callback: called with one human-readable line per
#: pipeline stage as it starts.
ProgressFn = Callable[[str], None]

#: Per-file progress callback for the pass 0+1 loop: ``tick(done, total)``.
TickFn = Callable[[int, int], None]


@dataclass
class BuildReport:
    """Summary of one ``build`` run."""

    root: Path
    db_path: Path
    parsed_files: int = 0  # units contributing an IR (freshly parsed + reused)
    reused_files: int = 0  # units re-linked from their stored IR (update only)
    vhdl_files: int = 0
    error_files: int = 0
    parse_error_count: int = 0
    skipped: dict[str, int] = field(default_factory=dict)  # reason -> count
    node_count: int = 0
    edge_count: int = 0
    unresolved_count: int = 0
    filelists_read: int = 0
    macros_defined: int = 0
    includes_resolved: int = 0
    includes_unresolved: int = 0
    both_branches: bool = False  # no defines given: ifdef alternatives at 0.6
    preproc_warning_count: int = 0
    warnings: list[str] = field(default_factory=list)  # config + filelist warnings
    # Diagnostics surfaced by `build -v` and persisted for `status --errors`:
    file_errors: dict[str, int] = field(default_factory=dict)  # relpath -> error count
    # relpath -> `file:line: message` details (capped per file in the parser)
    file_error_details: dict[str, list[str]] = field(default_factory=dict)
    preproc_warnings: list[str] = field(default_factory=list)  # full warning text
    incdirs: list[str] = field(default_factory=list)  # explicit `include search path
    # Count of source dirs auto-added to the `include search path (auto_incdirs).
    auto_incdir_count: int = 0
    # M7 semantic enrichment (only populated when `build --enrich` ran).
    enriched: bool = False
    enrich_backends: list[str] = field(default_factory=list)
    edges_upgraded: int = 0
    enrich_nodes_added: int = 0
    enrich_generates_unrolled: int = 0
    discrepancy_count: int = 0
    enrich_diagnostics: list[str] = field(default_factory=list)
    # M4/#64: pass-2 link was incremental (re-resolved only the dirty closure).
    incremental_link: bool = False
    # #119: the incremental link ran memory-bounded (no full prior-graph load).
    # When set, the linked graph is a *partial* delta, so report counts and the
    # whole-design summaries are taken from the DB after the scoped write, not
    # from the in-memory graph.
    bounded_link: bool = False
    # #454: an ``update`` changed nothing the design-wide summaries read, so it
    # kept the stored ones instead of recomputing them.
    summaries_kept: bool = False
    # Clean-file ref source ids the incremental link re-resolved (#64). Together
    # with the dirty files this bounds the scoped delta write to the changed rows.
    affected_srcs: set[str] = field(default_factory=set)
    # Reason the incremental linker fell back to a full re-link (None if not).
    incremental_link_skipped: str | None = None
    # Parser-worker failures isolated to their unit (the build continued; #65).
    worker_failures: int = 0
    # Scoping telemetry for an incremental link: refs re-resolved this run vs
    # total pass-2 refs. ``refs_reresolved ≪ refs_total`` is the #64 invariant
    # (a silent re-resolve-everything regression shows up here). 0/0 on a full link.
    refs_reresolved: int = 0
    refs_total: int = 0
    # Per-phase wall-clock (seconds), for capacity planning — chiefly the
    # parallel-build/merge feasibility question (does the parallelizable
    # discover+parse work dominate the serial pass-2 link?). ``parse_s`` fuses
    # pass 0 (preprocess) and pass 1 (parse): the pipeline streams parse tasks
    # to the worker pool as it preprocesses each unit, so the two cannot be
    # timed apart without serializing them. Surfaced by ``build --timings``.
    discover_s: float = 0.0
    parse_s: float = 0.0  # pass 0 (preprocess) + pass 1 (parse), interleaved
    link_s: float = 0.0  # pass 2 (link)
    enrich_s: float = 0.0  # pass 3 (M7 enrichment); 0.0 unless --enrich
    # Phase breakdown *within* enrich_s (see enrich._profile); empty unless
    # --enrich ran. Top-level keys (``slang:enrich``, ``slang:apply``) tile the
    # pass; ``parent/child`` keys (``slang/elaborate_root`` …) detail one.
    enrich_phase_s: dict[str, float] = field(default_factory=dict)
    # Integer tallies from the enrich pass (e.g. ``walk_instances``), to
    # normalize a phase's cost per unit of work. Empty unless --enrich ran.
    enrich_phase_counts: dict[str, int] = field(default_factory=dict)
    persist_s: float = 0.0  # serialize + write the database
    # #446: units an ``update`` found to re-parse while it ran, beyond the
    # dirty closure (relpath -> why): the macro state a stored unit read
    # changed (an include guard an earlier unit sets or stops setting), or a
    # file became or stopped being spliced into an earlier one.
    late_reparsed: dict[str, str] = field(default_factory=dict)


@dataclass
class UpdateReport:
    """Summary of one ``update`` run."""

    root: Path
    db_path: Path
    up_to_date: bool = False
    full_rebuild_reason: str | None = None  # incremental path not taken
    reparsed: dict[str, str] = field(default_factory=dict)  # relpath -> why
    removed: list[str] = field(default_factory=list)
    build: BuildReport | None = None  # None only when up_to_date
    elapsed_s: float = 0.0


def default_db_path(root: Path) -> Path:
    return root / DB_DIRNAME / DB_FILENAME


def find_db(start: Path) -> Path | None:
    """Locate the nearest database from *start* upward (git-style)."""
    for directory in [start.resolve(), *start.resolve().parents]:
        candidate = directory / DB_DIRNAME / DB_FILENAME
        if candidate.is_file():
            return candidate
    return None


@dataclass
class _Inputs:
    """Filelist/define/incdir inputs resolved once per run."""

    filelists: list[Filelist] = field(default_factory=list)
    defines: dict[str, str | None] = field(default_factory=dict)
    incdirs: list[Path] = field(default_factory=list)
    list_files: list[Path] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    filelists_read: int = 0


def _resolve_inputs(options: BuildOptions, base: Path) -> _Inputs:
    inputs = _Inputs(incdirs=list(options.incdirs))
    confine = None if options.allow_outside_root else base
    inputs.filelists = [parse_filelist(path, root=confine) for path in options.filelists]
    for fl in inputs.filelists:
        inputs.defines.update(flattened_defines(fl))
        inputs.incdirs.extend(flattened_incdirs(fl))
        inputs.list_files.extend(flattened_files(fl))
        inputs.warnings.extend(flattened_warnings(fl))
    inputs.defines.update(options.defines)  # config/CLI defines override filelist ones
    seen: set[Path] = set()
    inputs.filelists_read = sum(len(_walk_filelists(fl, seen)) for fl in inputs.filelists)
    return inputs


def _discover(
    root: Path, base: Path, options: BuildOptions, inputs: _Inputs, max_kb: int
) -> list[DiscoveredFile]:
    if inputs.filelists or options.sources:
        paths = list(inputs.list_files)
        for pattern in options.sources:
            paths.extend(glob_sources(base, pattern))
        return discover_from_paths(paths, base, exclude=options.exclude, max_file_size_kb=max_kb)
    return discover(root, exclude=options.exclude, max_file_size_kb=max_kb)


#: ``meta`` key: the discovered files moved after their includers (#443), as
#: a JSON list in compile order. Absent from databases built before #443.
INCLUDE_ORDER_META = "include_order"

#: ``meta`` key: the source files of a build with filelists, as a JSON list in the
#: order they compile (#581). ``null`` without filelists, where the order follows
#: from the files' names and :data:`INCLUDE_ORDER_META`.
FILELIST_ORDER_META = "filelist_order"
#: ``meta`` key: the :func:`_tool_fingerprint` of the tool that wrote the database
#: (#526), beside its ``tool_version``. Another tool may read the same sources
#: differently, so ``update`` rebuilds a database with another value, or with none
#: (from before the key), once.
TOOL_META = "tool_fingerprint"

#: ``meta`` key: how the stored parse results read the declarations of ports and
#: signals. Absent from databases built before a port and its body redeclaration
#: became one typed PORT (#450), ``"merged"`` before an ANSI port that continues the one
#: before it got its type (#482), ``"inherited"`` before it continued no port of
#: another `` `ifdef `` branch (#488), ``"per-branch"`` before a signal declared
#: by a type name alone kept that name (#514). A change to the reading that an
#: old parse result must not outlive takes a new value: ``update`` then rebuilds
#: a database with another one, once, if it holds a port or signal the change may
#: concern.
PORT_DECLS_META = "port_declarations"
PORT_DECLS_READING = "named-types"

#: ``meta`` key: the stored parse results keep a VHDL extended identifier's
#: case (#436). Absent from databases built before.
VHDL_NAMES_META = "vhdl_extended_names"

#: ``meta`` key: a concurrent VHDL assignment that waits for a clock edge is
#: stored as a register (#519). Absent from databases built before: ``update``
#: parses the units again that hold a concurrent VHDL assignment.
VHDL_REGISTERS_META = "vhdl_registers"

#: ``meta`` key: a port connection that is an expression has its facts stored
#: and is followed (#520). Absent from databases built before: ``update`` parses
#: the units again that hold such a connection.
PORT_EXPRESSIONS_META = "port_expressions"

#: ``meta`` key: the stored parse results say in which generate block a net and a
#: process are (#476). Absent from databases built before, whose nets in a block
#: SDC names still reach without the block: ``update`` rebuilds one, as any that
#: another tool wrote (#526), and ``merge`` says so.
NET_SCOPES_META = "net_scopes"

#: ``meta`` key: how positional connections and overrides are bound. Absent
#: from databases built before those of skipped branches were kept apart (#487),
#: ``"per-branch"`` before a blank connection took its place in the list (#508):
#: ``update`` rebuilds such a database once, if it may hold one of them.
POSITIONAL_META = "positional_bindings"
POSITIONAL_READING = "with-blanks"

#: ``meta`` key: how the stored parse results read macros. Absent from
#: databases built before a macro that only a skipped branch defines was open
#: for a test, and its stored event said so (#493): ``update`` rebuilds such a
#: database once, if it was built without defines and sets any macro.
#: ``per-branch`` on those built before a use of a macro stood for the text a
#: compile without defines has (#511): rebuilt once, if a skipped branch sets one.
MACRO_READING_META = "macro_reading"
MACRO_READING = "plain-text"

#: ``meta`` key: how the stored parse results bind the arguments of a task or
#: function call. Absent from databases built before those of skipped
#: `` `ifdef `` branches were kept apart (#510): ``update`` rebuilds such a
#: database once, if it was built without defines, holds a subroutine and tests
#: a macro.
SUBROUTINE_ARGS_META = "subroutine_arguments"
SUBROUTINE_ARGS_READING = "per-branch"

#: ``meta`` key: in which of the like-named modules that include a header its
#: names are resolved: the last one compiled, by ``build`` and ``update`` (#497).
#: Absent from databases an earlier ``update`` may have resolved in another.
HEADER_SCOPE_META = "header_scope"

#: ``meta`` key: how undeclared nets are stored: a reference to one is
#: ambiguous (#496), and its module declares it (#495). An earlier ``update``
#: may have rated a reference higher (no key), or left the module's edge out
#: (no key, or ``"ambiguous"``).
UNDECLARED_NETS_META = "undeclared_nets"
UNDECLARED_NETS = "ambiguous, declared"

#: ``meta`` key: how the stored clock summary judges a crossing, one of
#: :data:`CDC_READINGS`, oldest first. Absent from databases built before the
#: unpacked dimensions of a net counted for its width (#509); before
#: ``through-pins`` a false path on a pin of an instance waived every crossing on
#: the pin's net (#515); before ``every-launcher`` one from a register waived a
#: crossing that others launch, too (#517); before ``merged-instances`` one on
#: a net waived the crossings of other instances that share a module (#516); before
#: ``module-paths`` an SDC path that fits instances of two modules named both (#521);
#: before ``elements`` no stored process said which one element of a net it reads
#: (#548); before ``fed-through-pins`` a ``-to`` / ``-from`` pin that a path only
#: passes had no note (#518); before ``inout-pins`` a ``-to`` inout pin waived no
#: crossing past logic, and one before a reset had no note (#522); before
#: ``half-notes`` a half false path ``-through`` a net was noted when only crossings
#: past logic completed it (#523); before ``top-level-cells`` a ``get_cells``
#: name without a path named the instances of every level, and no stored edge
#: said ``-hierarchical`` (#521); before ``top-level-names`` a register, pin or
#: net name without a path did so for the nets (#582); before ``clock-names`` the
#: name of a clock or a power domain kept its braces, quotes and backslashes, and a
#: ``set_clock_groups`` object that names no clock had no note (#531); before
#: ``clock-objects`` a clock object that defines the clock on no net was only said
#: when no net has its name (#532); before ``source-pins`` the clock pin of a
#: register named no master clock as a ``-source``, and a ``-source`` that matches
#: no net was only said where a waiver asks for it (#533); before ``flat-indexes``
#: a flattened name with an index in brackets was bound to no net, or to the
#: register it names where no instance has the name (#530); before
#: ``slash-names`` a path through an instance whose own name holds a ``/``
#: (``\\m/u1``) named nothing (#529); before ``paths-from-top`` a path whose first
#: step is further down than the top level named what it fits there (#647).
#: ``update`` rebuilds a database from before ``elements`` once, if a process reads
#: a net of several bits, and parses the SDC files with
#: ``-hierarchical`` again in one from before ``top-level-names``, and those with such
#: a name in one from before ``clock-names``, or a clock without an object in one
#: from before ``clock-objects``, or a ``-source`` clock pin in one from before
#: ``source-pins``, or a flattened name with an index in one from before
#: ``flat-indexes``, or any with a path in one from before ``slash-names``, if an
#: instance has such a name, or one with a path and ``-hierarchical`` in one from
#: before ``paths-from-top``. For the others
#: the graph is right as it is, so it recomputes the summaries once, if the
#: database holds what they read otherwise (:func:`_outdated_reading`).
CDC_READING_META = "cdc_reading"
CDC_READINGS = (
    "unpacked-dims",
    "through-pins",
    "every-launcher",
    "merged-instances",
    "module-paths",
    "elements",
    "fed-through-pins",
    "inout-pins",
    "half-notes",
    "top-level-cells",
    "top-level-names",
    "clock-names",
    "clock-objects",
    "source-pins",
    "flat-indexes",
    "slash-names",
    "paths-from-top",
)
CDC_READING = CDC_READINGS[-1]


def _later_readings(reading: str | None) -> tuple[str, ...]:
    """The :data:`CDC_READINGS` that came after *reading*."""
    return CDC_READINGS[CDC_READINGS.index(reading) + 1 if reading in CDC_READINGS else 0 :]


def _outdated_reading(store: SqliteStore, reading: str | None) -> str:
    """What the stored clock summary, computed with *reading*
    (:data:`CDC_READING_META`), may have judged wrongly from a graph that is
    right, or ``""``."""
    later = _later_readings(reading)
    if "unpacked-dims" in later and any(
        many_elements(dims) and not multi_bit(type_text)
        for type_text, dims in store.load_unpacked_net_types()
    ):
        # An array of single bits counted as one bit, so an unsafe crossing
        # reads as synchronized (#509).
        return "the width of unpacked arrays"
    if "through-pins" in later and store.has_false_path_pins():
        return "false paths that keep to the pin they name"
    if "every-launcher" in later and store.has_false_path_objects():
        return "false paths judged for every launching register"
    if "merged-instances" in later and store.has_false_path_objects():
        return "false paths that keep to the instance they name"
    if "module-paths" in later and (store.has_false_path_objects() or store.has_clock_paths()):
        return "SDC paths that fit two modules naming nothing"
    if "fed-through-pins" in later and store.has_false_path_pins():
        return "the note for false paths on a pin that a path only passes"
    if "inout-pins" in later and store.has_false_path_pins():
        return "false paths on an inout pin, or on a pin before a reset"
    if "half-notes" in later and store.has_false_path_objects():
        return "the note for half false paths through a net"
    if "top-level-cells" in later and store.has_false_path_objects():
        return "get_cells names without a path naming the top level only"
    if "top-level-names" in later and store.has_bare_net_objects():
        return "register, pin and net names without a path naming the top level only"
    if "clock-names" in later and store.has_clock_groups():
        return "the warning for a set_clock_groups object that names no clock"
    if "clock-objects" in later and store.has_clock_objects():
        return "the warning for an SDC clock object that defines the clock on no net"
    if "source-pins" in later and store.has_clock_objects("sources"):
        return "the -source objects of SDC generated clocks"
    if "paths-from-top" in later and store.has_object_paths():
        return "SDC paths starting at the top level"
    return ""


#: ``-hierarchical``, ``-hier`` or a shorter form in the text of an SDC file:
#: one without needs no new parse for #521 and #582.
_MAYBE_HIERARCHICAL_RE = re.compile(rb"-h(?!old\b)")
#: The same with a path after it in the query (``-hier u_bb/A``), whatever the
#: hierarchy separator (#647).
_HIERARCHICAL_PATH_RE = re.compile(rb"-h(?!old\b)[^\]]*[/:|@^]")


#: A clock or power domain named by a word that Tcl takes characters out of,
#: braces, quotes or backslashes, at its creation or its use (#531). The words
#: before the name may end in a continued line.
_QUOTED_NAME_RE = re.compile(
    rb"(?:-(?:name|group|master_clock|domain)|create_power_domain)[\s\\]+"
    rb"(?:[{\"]|[^\s\\]+\\[^\r\n])|get_clocks[^\]\r\n]*[\"\\]"
)


#: A flattened name with an index in brackets (``m_u1[0]_u``, #530). A bit of a
#: register or a bus (``data_o[3]``) reads the same, and costs one more parse.
_FLAT_INDEX_RE = re.compile(rb"[\w$\]]_[\w$]*\[\s*(?:\d+|\*)\s*\]|\]_\w")


def _text_of(path: Path) -> bytes:
    """What *path* holds, or nothing if it cannot be read: then it is not
    among the discovered files, or pass 0 reports it."""
    try:
        return path.read_bytes()
    except OSError:
        return b""


def _include_order(
    discovered: list[DiscoveredFile], base: Path, options: BuildOptions, inputs: _Inputs
) -> tuple[list[DiscoveredFile], list[str]]:
    """Compile order with every file that another discovered file includes moved
    last (#443), and the moved relpaths in their new order.

    Discovery order (no filelist) is sorted by path, which is our order, not
    the user's: no simulator compiles a ``.svh`` as a unit of its own. A
    header that sorted before its includer used to be preprocessed standalone
    first; its `` `define``s (an include guard above all) went into the shared
    macro table, so its includer's `` `include `` came out empty. Moving the
    included files after every includer lets the includer splice them; the
    moved files are then skipped as ``included``, and one that no unit
    consumed (an `` `include `` in a branch the compile skips) still parses
    standalone, at the end. A filelist's order is the compile's and is kept.

    Only SystemVerilog/Verilog files are scanned and moved (they share the
    macro table); see :meth:`Preprocessor.include_targets` for the scan.
    """
    if inputs.filelists:
        return discovered, []
    hdl = [
        f
        for f in discovered
        if f.skipped_reason is None and f.language in (Language.SYSTEMVERILOG, Language.VERILOG)
    ]
    if len(hdl) < 2:
        return discovered, []
    scanner = Preprocessor(
        base=base,
        incdirs=inputs.incdirs,
        auto_incdirs=source_dirs(discovered, base) if options.auto_incdirs else [],
    )
    names = {f.relpath for f in hdl}
    included: set[str] = set()
    for found in hdl:
        try:
            targets = scanner.include_targets(found.path)
        except OSError:
            continue  # unreadable now: pass 0 reports it
        included.update(t for t in targets if t != found.relpath and t in names)
    if not included:
        return discovered, []
    ordered = [f for f in discovered if f.relpath not in included]
    ordered += [f for f in discovered if f.relpath in included]
    return ordered, [f.relpath for f in ordered if f.relpath in included]


def _filelist_order(discovered: list[DiscoveredFile], inputs: _Inputs) -> str:
    """The value of :data:`FILELIST_ORDER_META`."""
    return json.dumps([f.relpath for f in discovered] if inputs.filelists else None)


def _reordered(stored: str | None, now: str) -> bool:
    """Whether files that both of two :func:`_filelist_order` values name compile in
    another order. A file that only one names moves none of the others."""
    before, after = json.loads(stored or "null"), json.loads(now)
    if before is None or after is None:
        return before != after
    kept = set(before).intersection(after)
    return [path for path in before if path in kept] != [path for path in after if path in kept]


def options_hash(base: Path, options: BuildOptions, inputs: _Inputs) -> str:
    """Fingerprint of the effective build inputs.

    A mismatch invalidates incremental updates: defines and incdirs feed the
    preprocessor globally (filelist ``+define+``/``+incdir+`` included), and
    sources/exclude/size/library settings change the file set or routing.
    Pure filelist *membership* changes are not part of the hash — they show
    up as added/removed files in the ordinary hash diff.
    """

    def rel(path: Path) -> str:
        return Path(os.path.relpath(Path(path).resolve(), base)).as_posix()

    payload = {
        "defines": sorted((k, v) for k, v in inputs.defines.items()),
        "incdirs": [rel(d) for d in inputs.incdirs],
        # Toggling auto-incdir changes which `include``s resolve, so an
        # incremental reuse of a build made with the other setting is invalid.
        # The derived dir list is a function of the (already-hashed) file set,
        # so only the flag itself needs fingerprinting.
        "auto_incdirs": options.auto_incdirs,
        # Lifting root containment changes which filelist sources/includes
        # resolve, so an incremental reuse across a flag flip is invalid.
        "allow_outside_root": options.allow_outside_root,
        "sources": sorted(options.sources),
        "exclude": sorted(options.exclude),
        "max_file_size_kb": options.max_file_size_kb,
        # cocotb DUT resolution keys off the configured tops, so a change to
        # them must invalidate an incremental reuse of the prior build.
        "top": sorted(options.top),
        "vhdl_libraries": sorted((name, rel(p)) for name, p in options.vhdl_libraries.items()),
        "filelists": [rel(p) for p in options.filelists],
        # Enrichment rewrites the graph, so toggling it (or its backend set)
        # must invalidate an incremental reuse of a non-enriched build.
        "enrich": options.enrich,
        "enrich_backends": sorted(options.enrich_backends),
    }
    if options.hierarchy_separator != "/":
        payload["hierarchy_separator"] = options.hierarchy_separator
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def static_meta(options: BuildOptions) -> str:
    """The ``cdc_static`` meta value of *options* (#237): its ``[cdc] static``
    list, sorted and deduplicated (order does not matter). Not part of
    :func:`options_hash`: like an SDC edit, a change to it makes ``update``
    run the incremental path, whose summaries then see it."""
    return json.dumps(sorted(set(options.static)))


def quasi_static_meta(options: BuildOptions) -> str:
    """The ``cdc_quasi_static`` meta value of *options* (#827), like
    :func:`static_meta`."""
    return json.dumps(sorted(set(options.quasi_static)))


def clock_cells_of(options: BuildOptions) -> list[tuple[str, str, str]]:
    """The ``[cdc] clock_cells`` entries of *options* (#819), sorted and
    deduplicated, so the build and the meta key read one list."""
    return sorted(
        {(cell, clock_in, clock_out) for cell, clock_in, clock_out in options.clock_cells}
    )


def clock_cells_meta(options: BuildOptions) -> str:
    """The ``cdc_clock_cells`` meta value of *options* (#819), like
    :func:`static_meta`: JSON ``[[cell, clock_in, clock_out], ...]``."""
    return json.dumps([list(entry) for entry in clock_cells_of(options)])


def implies_of(options: BuildOptions) -> list[tuple[str, str]]:
    """The ``[rdc] implies`` pairs of *options* (#823), sorted and deduplicated,
    so the build and the meta key read one list."""
    return sorted({(x, y) for x, y in options.implies})


def implies_meta(options: BuildOptions) -> str:
    """The ``rdc_implies`` meta value of *options* (#823), like
    :func:`static_meta`: JSON ``[[reset, implied reset], ...]``."""
    return json.dumps([list(pair) for pair in implies_of(options)])


def summary_settings(options: BuildOptions) -> dict[str, Any]:
    """The ``[cdc] reset_reads`` (#820), ``quasi_static`` (#827),
    ``clock_cells`` (#819) and ``[rdc] implies`` (#823) keyword arguments of the
    summary builders, each only when set, as :func:`summary_inputs` holds them,
    so the calls read as before."""
    settings: dict[str, Any] = {}
    if options.reset_reads != DEFAULT_RESET_READS:
        settings["reset_reads"] = options.reset_reads
    if options.quasi_static:
        settings["quasi_static"] = list(options.quasi_static)
    if options.clock_cells:
        settings["clock_cells"] = clock_cells_of(options)
    if options.implies:
        settings["implies"] = implies_of(options)
    return settings


def same_clock_meta(options: BuildOptions) -> str:
    """The ``cdc_same_clock`` meta value of *options* (#248): its ``[cdc]
    same_clock`` groups in canonical form (``clocks.same_clock_groups``).
    Not part of :func:`options_hash`; a change makes ``update`` recompute
    the summaries, like :func:`static_meta`."""
    from hdl_kgraph.graph.clocks import same_clock_groups

    return json.dumps(same_clock_groups(options.same_clock))


def async_groups_meta(options: BuildOptions) -> str:
    """The ``cdc_async_groups`` meta value of *options* (#276): its ``[cdc]
    async_groups`` mode as a JSON string. Not part of :func:`options_hash`;
    a change makes ``update`` recompute the summaries, like :func:`static_meta`."""
    return json.dumps(options.async_groups)


def reset_reads_meta(options: BuildOptions) -> str:
    """The ``cdc_reset_reads`` meta value of *options* (#820): its ``[cdc]
    reset_reads`` mode as a JSON string, like :func:`async_groups_meta`."""
    return json.dumps(options.reset_reads)


@functools.lru_cache(maxsize=1)
def _tool_fingerprint() -> str:
    """The version and the sources of the installed tool: a checkout keeps its
    version while the code that computes the summaries changes."""
    digest = hashlib.sha256(__version__.encode())
    package = Path(__file__).parent
    for path in sorted(package.rglob("*.py")):
        digest.update(path.relative_to(package).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def tool_change(meta: Mapping[str, str]) -> str | None:
    """How the tool that wrote a database with *meta* differs from this one, or
    None if it is the same, by version and by its installed sources (#526)."""
    wrote = meta.get("tool_version")
    # The version too: one from before the key writes its version and leaves the
    # key of the tool before it.
    if wrote == __version__ and meta.get(TOOL_META) == _tool_fingerprint():
        return None
    if wrote != __version__:
        return f"the tool changed ({wrote or 'unknown version'} -> {__version__})"
    if TOOL_META not in meta:
        return f"the database does not record which sources of {__version__} built it"
    return f"the installed sources of the tool changed ({__version__})"


def summary_inputs(options: BuildOptions) -> str:
    """What the summaries, the derived TEST_COVERS edges and the SDC clock
    evidence are computed from besides the ``nodes`` and ``edges`` rows (#454):
    the tool, ``[build].top`` and the ``[cdc]`` settings, each as given (a new
    order counts as a change). An ``update`` that changes no row keeps them
    only if this is unchanged too."""
    inputs = {
        "tool": _tool_fingerprint(),
        "top": list(options.top),
        "static": list(options.static),
        "same_clock": [list(group) for group in options.same_clock],
        "async_groups": options.async_groups,
    }
    # Only when set (#820, #827), so the summaries of a database built before
    # them are kept.
    if options.reset_reads != DEFAULT_RESET_READS:
        inputs["reset_reads"] = options.reset_reads
    if options.quasi_static:
        inputs["quasi_static"] = list(options.quasi_static)
    if options.clock_cells:  # #819, likewise
        inputs["clock_cells"] = [list(entry) for entry in clock_cells_of(options)]
    if options.implies:  # #823, likewise
        inputs["implies"] = [list(pair) for pair in implies_of(options)]
    return json.dumps(inputs, sort_keys=True)


def unmatched_warnings(store: SqliteStore) -> list[str]:
    """The build warnings for the ``[cdc] static`` / ``same_clock`` names and
    SDC case-analysis / generated-clock objects that match no net (#254), and for
    the `` `ifdef `` branches whose clocks were not all analysed (#639), and for the
    clock pins on an unknown bit of a net (#661), read from the stored clock summary
    (``clocks.unmatched_lines``)."""
    from hdl_kgraph.graph.bits import undecided_lines
    from hdl_kgraph.graph.branch_compiles import left_out_lines
    from hdl_kgraph.graph.clocks import unmatched_lines

    raw = store.load_summary("clock_domains")
    if not raw:
        return []
    try:
        payload = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(payload, dict):
        return []
    return unmatched_lines(payload) + left_out_lines(payload) + undecided_lines(payload)


def header_copy_warnings(store: SqliteStore) -> list[str]:
    """The build warnings for the like-named modules of several files that
    include one header (#512), read from the stored graph."""
    with store._connect() as conn:
        return shared_header_warnings(conn)


#: How many processes :func:`unclear_clock_warnings` names.
_MAX_UNCLEAR_CLOCKS = 5


def unclear_clock_warnings(store: SqliteStore) -> list[str]:
    """One build warning for all processes that wait for an edge, but none that
    could be told to be the clock (#631, #646)."""
    found = store.load_unclear_clocks()
    if not found:
        return []
    names = [
        f"{file}:{line} ({' or '.join(terms)})" for file, line, terms in found[:_MAX_UNCLEAR_CLOCKS]
    ]
    if len(found) > len(names):
        names.append(f"{len(found) - len(names)} more")
    return [
        f"{len(found)} process(es) have no clear clock: {', '.join(names)}. Crossings into or "
        "out of them can be missing; in SystemVerilog the clock is the one edge the body does "
        "not read, in VHDL the one rising_edge, or 'event with a level, tests"
    ]


def macro_clock_warnings(store: SqliteStore) -> list[str]:
    """The build warning for the clocks that a macro picks, if another build has another
    text of it."""
    with store._connect() as conn:
        found = summaries.macro_clocks(conn)
    text = clock_macros.describe(found[: summaries.MAX_MACRO_CLOCKS], len(found))
    return [text] if text else []


def run_build(
    root: Path,
    db_path: Path | None = None,
    options: BuildOptions | None = None,
    progress: ProgressFn | None = None,
    tick: TickFn | None = None,
) -> BuildReport:
    return _execute(
        root,
        db_path,
        options if options is not None else BuildOptions(),
        progress=progress,
        tick=tick,
    )


# Pass-1 parse tasks run in pool workers. Tree-sitter parser objects are not
# picklable, so each worker process builds its own lazily; everything that
# crosses the process boundary (str, LineOrigin, FileIR) is a plain dataclass.
_WORKER_SV_PARSER: SystemVerilogParser | None = None
_WORKER_VHDL_PARSER: VhdlParser | None = None
_WORKER_C_PARSER: CParser | None = None
_WORKER_CPP_PARSER: CppParser | None = None
_WORKER_PYTHON_PARSER: PythonParser | None = None
_WORKER_SDC_PARSER: SdcParser | None = None
_WORKER_UPF_PARSER: UpfParser | None = None
_WORKER_TCL_SCRIPT_PARSER: TclScriptParser | None = None
_WORKER_PERL_PARSER: PerlParser | None = None
_WORKER_SLN_PARSER: SlnParser | None = None


def _parse_sv_task(relpath: str, text: str, line_map: list[LineOrigin]) -> FileIR:
    """Parse one already-expanded SV/Verilog unit (pool worker entry point)."""
    global _WORKER_SV_PARSER
    if _WORKER_SV_PARSER is None:
        _WORKER_SV_PARSER = SystemVerilogParser()
    return _WORKER_SV_PARSER.parse(Path(relpath), text, line_map=line_map)


def _parse_vhdl_task(relpath: str, text: str, library: str) -> FileIR:
    """Parse one VHDL unit (pool worker entry point)."""
    global _WORKER_VHDL_PARSER
    if _WORKER_VHDL_PARSER is None:
        _WORKER_VHDL_PARSER = VhdlParser()
    return _WORKER_VHDL_PARSER.parse(Path(relpath), text, library=library)


def _parse_c_task(relpath: str, text: str) -> FileIR:
    """Parse one C unit for DPI-C linking (pool worker entry point)."""
    global _WORKER_C_PARSER
    if _WORKER_C_PARSER is None:
        _WORKER_C_PARSER = CParser()
    return _WORKER_C_PARSER.parse(Path(relpath), text)


def _parse_cpp_task(relpath: str, text: str) -> FileIR:
    """Parse one C++ unit for DPI-C linking (pool worker entry point)."""
    global _WORKER_CPP_PARSER
    if _WORKER_CPP_PARSER is None:
        _WORKER_CPP_PARSER = CppParser()
    return _WORKER_CPP_PARSER.parse(Path(relpath), text)


def _parse_python_task(relpath: str, text: str, tops: list[str]) -> FileIR:
    """Parse one cocotb testbench (pool worker entry point). *tops* are the
    configured top modules used to resolve the DUT (else a filename heuristic)."""
    global _WORKER_PYTHON_PARSER
    if _WORKER_PYTHON_PARSER is None:
        _WORKER_PYTHON_PARSER = PythonParser()
    return _WORKER_PYTHON_PARSER.parse(Path(relpath), text, tops=tops)


def _parse_sdc_task(relpath: str, text: str) -> FileIR:
    """Parse one SDC/XDC constraint file (M10 — pool worker entry point)."""
    global _WORKER_SDC_PARSER
    if _WORKER_SDC_PARSER is None:
        _WORKER_SDC_PARSER = SdcParser()
    return _WORKER_SDC_PARSER.parse(Path(relpath), text)


def _parse_upf_task(relpath: str, text: str) -> FileIR:
    """Parse one UPF power-intent file (M10 — pool worker entry point)."""
    global _WORKER_UPF_PARSER
    if _WORKER_UPF_PARSER is None:
        _WORKER_UPF_PARSER = UpfParser()
    return _WORKER_UPF_PARSER.parse(Path(relpath), text)


def _parse_tcl_script_task(relpath: str, text: str) -> FileIR:
    """Parse one Tcl flow script (M10 — pool worker entry point)."""
    global _WORKER_TCL_SCRIPT_PARSER
    if _WORKER_TCL_SCRIPT_PARSER is None:
        _WORKER_TCL_SCRIPT_PARSER = TclScriptParser()
    return _WORKER_TCL_SCRIPT_PARSER.parse(Path(relpath), text)


def _parse_tcl_task(relpath: str, text: str) -> FileIR:
    """Route a TCL-family unit to its parser by suffix.

    ``.upf`` → UPF power intent, ``.tcl`` → flow script, else (``.sdc``/``.xdc``)
    → SDC/XDC timing constraints.
    """
    suffix = Path(relpath).suffix
    if suffix in UPF_SUFFIXES:
        return _parse_upf_task(relpath, text)
    if suffix in SCRIPT_SUFFIXES:
        return _parse_tcl_script_task(relpath, text)
    return _parse_sdc_task(relpath, text)


def _parse_perl_task(relpath: str, text: str) -> FileIR:
    """Parse one Perl codegen script (M10 — pool worker entry point)."""
    global _WORKER_PERL_PARSER
    if _WORKER_PERL_PARSER is None:
        _WORKER_PERL_PARSER = PerlParser()
    return _WORKER_PERL_PARSER.parse(Path(relpath), text)


def _parse_sln_task(relpath: str, text: str) -> FileIR:
    """Parse one Cadence Perspec SLN file (M10 — pool worker entry point)."""
    global _WORKER_SLN_PARSER
    if _WORKER_SLN_PARSER is None:
        _WORKER_SLN_PARSER = SlnParser()
    return _WORKER_SLN_PARSER.parse(Path(relpath), text)


def _select_fallback(
    found: DiscoveredFile,
    ir: FileIR,
    pp: PreprocessedFile,
    preprocessor: Preprocessor,
    macros: MacroTable,
) -> tuple[FileIR, PreprocessedFile]:
    """Parse *found*, whose both-branches text (*ir*, *pp*) does not parse,
    with the conditionals that break it resolved to the branches a compile
    without defines selects (#408, #440: :mod:`.parser.fallback`), if that
    text parses or parses better: with fewer errors, none of them new, and no
    design unit or instance of shared code lost (#441, :mod:`.parser.reparse`).
    *macros* is the table the unit started from.

    The unit is a file with its headers spliced in, the granularity the
    preprocessor and the parser work at. Only the parsed text changes: the
    unit's preprocessor record (*pp*: macro table events, includes, macro
    uses) stays the both-branches one the build applied, so later units and
    the stored replay log are unchanged. It gains the macro state that the
    other texts read (#446) and the headers they include (#484), as the result
    depends on both, and the text in use its INCLUDES edges. A header that the
    both-branches text does not include is still parsed as a unit of its own:
    later units see the macros it defines, which this unit's record does not
    have. A warning names the conditionals, the first error
    the fallback avoids, the errors that remain, and what goes with the
    skipped branches; or it says why the fallback was rejected.
    """

    def expand(conditionals: Sequence[Conditional] | None) -> PreprocessedFile:
        reader = preprocessor.selecting(macros.copy(), conditionals)
        reader.varied = pp.varied  # what a branch dropped here defines counts, too (#664)
        reader.others = pp.others
        return reader.preprocess(found.path)

    def parse(text: PreprocessedFile) -> FileIR:
        return _parse_sv_task(found.relpath, text.text, text.line_map)

    result = fallback.resolve(fallback.Reading(pp, ir), expand, parse)
    tests, expands = dict(pp.macro_tests), dict(pp.macro_expands)
    states = dict(pp.macro_states)
    hashes = dict(pp.header_hashes)
    for text in result.expanded:
        tests = {**text.macro_tests, **tests}
        expands = {**text.macro_expands, **expands}
        states = {**text.macro_states, **states}
        hashes = {**text.header_hashes, **hashes}
    known = {_include_key(event) for event in pp.includes}
    others = {_include_key(e): e for text in result.expanded for e in text.includes}
    pp = replace(
        pp,
        macro_tests=tests,
        macro_expands=expands,
        fallback_includes=[event for key, event in others.items() if key not in known],
        header_hashes=hashes,
        macro_states=states,
    )
    count = ir.parse_error_count
    if result.reading is None:
        first = f": {ir.parse_errors[0]}" if ir.parse_errors else ""
        note = (
            f"{found.relpath}: {fallback.NOTE}{count} error(s){first}); "
            "kept it, as the branches a compile without defines selects parse no better "
            f"({result.rejected})"
        )
        return ir, replace(pp, warnings=[*pp.warnings, note])
    new, text = result.reading.ir, result.reading.pp
    rows = [(a, b) for a, b, known in text.resolved_rows if known in result.conditionals]
    cut_statements.mark(new.nodes, text.text, text.line_map, rows)
    named = ", ".join(f"{d} at {f}:{line}" for f, line, d in result.conditionals[:3])
    if len(result.conditionals) > 3:
        named += f" and {len(result.conditionals) - 3} more"
    avoided = reparse.avoided_error(new, text.line_map, ir, pp.line_map)
    remaining = ""
    if new.parse_error_count:
        remaining = f"{new.parse_error_count} error(s) remain: {new.parse_errors[0]}; "
    dropped = reparse.dropped_alternatives(new, ir)
    if dropped:
        remaining += f"dropped with the skipped branches: {dropped}; "
    unseen = fallback.dropped_signals(pp, [ir, new], result.conditionals)
    if unseen:
        remaining += f"crossings over signals of the skipped branches are not listed: {unseen}; "
    note = (
        f"{found.relpath}: {fallback.NOTE}{count} error(s)"
        f"{f': {avoided}' if avoided else ''}); "
        f"parsed the branches a compile without defines selects instead ({named}); "
        f"{remaining}"
        "pass the compile's defines (-D NAME or +define+NAME) to choose the branches"
    )
    added = [event for event in text.includes if _include_key(event) not in known]
    # A header the text in use lacks is content the graph lacks.
    places = tuple(f"{e.file}:{e.line}: " for e in added if e.resolved is None)
    missing = [w for w in text.warnings if w.startswith(places) and "`include" in w]
    return new, replace(
        pp,
        text=text.text,
        line_map=text.line_map,
        includes=[*pp.includes, *added],
        warnings=[*pp.warnings, *dict.fromkeys(missing), note],
    )


def _include_key(event: IncludeEvent) -> tuple[str, int, str, str | None]:
    return event.file, event.line, event.path_text, event.resolved


def _spliced_headers(lite: tuple[str, str, str]) -> list[str]:
    """The headers a clean unit may splice nodes of (*lite*: its row without
    the IR), those that only a fallback text includes too (#484)."""
    other = json.loads(lite[2]).get("fallback") or {"included": []}
    return [*json.loads(lite[1]), *other["included"]]


def _effective_jobs(options: BuildOptions, candidates: int, candidate_bytes: int) -> int:
    """Parse workers for this run; explicit ``--jobs`` wins over the auto heuristic."""
    if options.jobs is not None:
        return max(1, options.jobs)
    if candidates < MIN_PARALLEL_FILES or candidate_bytes < MIN_PARALLEL_KB * 1024:
        return 1
    return min(os.cpu_count() or 1, DEFAULT_JOBS_CAP)


@dataclass
class _PendingUnit:
    """One non-skipped unit awaiting finalization, kept in discovery order."""

    found: DiscoveredFile
    ir: FileIR | None = None  # ready: reused unit's decoded IR
    thunk: Callable[[], FileIR] | None = None  # serial parse, deferred to result()
    future: Future[FileIR] | None = None  # in-flight pool parse
    pp: PreprocessedFile | None = None  # SV fresh parse: PreprocEmitter input
    reused: bool = False
    # SV unit that kept skipped branches: the macro table it started from,
    # for the select-mode fallback (#408)
    select_macros: MacroTable | None = None

    def ready(self) -> bool:
        return self.future is None or self.future.done()

    def result(self) -> FileIR:
        """Materialize the IR. Deferring the serial parse here routes both the
        serial and pool paths through ``finalize``'s worker-failure guard (#65)."""
        if self.ir is not None:
            return self.ir
        if self.thunk is not None:
            return self.thunk()
        return self.future.result()  # type: ignore[union-attr]


class _CalleesChanged(Exception):
    """An ``update`` changed a package task that a clean unit's clocked
    process looked up (#284), or a primitive that it has an instance of
    (#629): that unit must be re-parsed too. *files* are the files declaring
    those processes and instances, each with the reason."""

    def __init__(self, files: dict[str, str]) -> None:
        super().__init__(sorted(files))
        self.files = files


class _HeaderUnitsChanged(Exception):
    """An ``update`` parses a header again, or no longer, as a unit of its own
    while a clean unit splices it (#484). The bounded link would replace that
    unit's nodes with the header's, so it must be re-parsed too. Or a header is
    now shared by like-named modules of several files, or no longer, so that its
    nodes have other ids in a clean unit (#512). *files* are these clean units,
    each with the reason."""

    def __init__(self, files: dict[str, str]) -> None:
        super().__init__(sorted(files))
        self.files = files


#: ``pkg.name`` -> the distinct declarations of that package task or function.
_TaskIndex = dict[str, frozenset[PackageTask]]


def _task_index(entries: Iterable[tuple[str, PackageTask]]) -> _TaskIndex:
    found: dict[str, set[PackageTask]] = {}
    for key, task in entries:
        found.setdefault(key, set()).add(task)
    return {key: frozenset(tasks) for key, tasks in found.items()}


def _ir_tasks(ir: FileIR) -> list[tuple[str, str, PackageTask]]:
    """``(id, key, declaration)`` of the tasks, functions and clocking blocks of *ir* that
    calls and events in other files may reach: the key is ``pkg.name`` or that of a design
    unit (:func:`task_key`)."""
    return [
        (n.id, task_key(n.qualified_name, n.attrs), PackageTask.of(n.attrs))
        for n in ir.nodes
        if n.kind in CALLED_KINDS and has_facts(n.attrs)
    ]


def _ir_task_calls(ir: FileIR) -> set[str]:
    """The other files' package tasks and functions *ir*'s code looked up."""
    return {
        str(key)
        for n in ir.nodes
        if n.kind in CALLER_KINDS
        for key in n.attrs.get("task_calls") or ()
    }


def _with_callees(keys: Iterable[str], *indexes: _TaskIndex) -> set[str]:
    """*keys* and the subroutines that those call, by the declarations in *indexes*: they
    may use a variable of a package (#704)."""
    found: set[str] = set()
    todo = list(keys)
    while todo:
        key = todo.pop().rpartition(CALL_PATH_SEP)[2]
        if key not in found:
            found.add(key)
            todo += [
                callee
                for index in indexes
                for task in index.get(key, ())
                for callee, _always in task.shared.calls
            ]
    return found


class _CheckedOnly(Exception):
    """The link of a :func:`preview_update` stops here: every check that can have
    a clean unit parsed again (:class:`_HeaderUnitsChanged`) is done."""

    def __init__(self, report: BuildReport) -> None:
        super().__init__()
        self.report = report


def _resolve_package_tasks(
    irs: list[FileIR],
    units: dict[str, StoredUnit],
    callers: list[tuple[int, str, PreprocessedFile]],
    store: SqliteStore | None,
    dirty_files: set[str] | None,
) -> None:
    """Re-parse the units whose processes call a package task or function of
    another file, with its arguments (#576) and body (#284).

    Pass 1 parses each unit alone, so such a call is first left unresolved,
    and the process records the ``pkg.name`` names it looked up
    (``task_calls``). Once every unit is parsed, the index of the packages'
    declarations is known: a caller is parsed again with those of its names, if
    one of them does more than to read its arguments. The parser asks which of
    the `` `ifdef `` branches they are in (#575).

    On ``update`` (*store* given) the index also holds the clean units'
    declarations, read from the database. If one a clean unit looked up changed,
    that unit's facts are stale: :class:`_CalleesChanged` names it so
    ``run_update`` re-parses it too, which keeps ``update`` equal to ``build``.
    """
    entries = [(key, task) for ir in irs for _id, key, task in _ir_tasks(ir)]
    if store is not None:
        dirty = dirty_files or set()
        # The re-parsed units' nodes (a reused clean unit's IR is in *irs* too).
        fresh_ids = {n.id for ir in irs if ir.path in dirty for n in ir.nodes}
        stored_tasks, stored_callers = store.load_package_task_facts()
        if any(is_header_copy(node_id) for node_id, _file, _keys in stored_callers):
            fresh_ids |= {i for ir in irs if ir.path in dirty for i in header_copy_ids(ir)}
        old = _task_index((key, task) for _id, _file, key, task in stored_tasks)
        entries += [
            (key, task)
            for node_id, file, key, task in stored_tasks
            if file not in dirty and node_id not in fresh_ids
        ]
        index = _task_index(entries)
        changed = {key for key in old.keys() | index.keys() if old.get(key) != index.get(key)}
        stale = {
            file: f"calls package task {sorted(hit)[0]}"
            for node_id, file, keys in stored_callers
            if changed
            and file not in dirty
            and node_id not in fresh_ids
            and (hit := changed & _with_callees(keys, old, index))
        }
        if stale:
            raise _CalleesChanged(stale)
    else:
        index = _task_index(entries)
    if not index:
        return
    parser: SystemVerilogParser | None = None
    for position, relpath, pp in callers:
        ir = irs[position]
        called = _with_callees(_ir_task_calls(ir), index)
        extern = {key: sorted(index[key]) for key in sorted(called) if key in index}
        if not any(task.moves for tasks in extern.values() for task in tasks):
            continue
        parser = parser or SystemVerilogParser()
        fresh = parser.parse(Path(relpath), pp.text, line_map=pp.line_map, extern_tasks=extern)
        PreprocEmitter().emit(pp, fresh)
        irs[position] = fresh
        # Only the IR is new: what the unit read (`macro_deps`, #483) and set
        # is the same text's.
        units[relpath] = replace(units[relpath], ir=ir_codec.ir_to_json(fresh))


def _resolve_primitives(
    irs: list[FileIR],
    store: SqliteStore | None,
    dirty_files: set[str] | None,
    clean_headers: Set[str] | None,
) -> primitives.Primitives:
    """The user-defined primitives of the design (#629), which
    :func:`~hdl_kgraph.graph.primitives.expand` follows.

    On ``update`` (*store* given) :class:`_CalleesChanged` names the clean units
    with an instance that is of another declaration now. *clean_headers* is given
    if *irs* lacks the clean units: the headers that these splice. Their
    declarations then come from the database.
    """
    found = primitives.declared_in(irs)
    now = primitives.primitives_of(found.values())
    if store is None:
        return now
    dirty = dirty_files or set()
    stored = store.load_primitive_facts(now)
    if clean_headers is not None:
        for node_id, unit, name, declared in stored:
            spliced = declared.file != unit and declared.file in clean_headers
            if declared.file not in dirty and (unit not in dirty or spliced):
                found.setdefault(node_id, (name, declared))
        now = primitives.primitives_of(found.values())
    old = primitives.primitives_of((name, declared) for _id, _unit, name, declared in stored)
    changed = {name for name in old.keys() | now.keys() if old.get(name) != now.get(name)}
    if changed:
        fresh = [ir for ir in irs if ir.path in dirty]
        fresh_ids = {n.id for ir in fresh for n in ir.nodes}.union(*map(header_copy_ids, fresh))
        stale = {
            file: f"has an instance of primitive {target}"
            for node_id, file, target in store.load_instances_of(changed)
            if file not in dirty
            and node_id not in fresh_ids
            and primitives.chosen(old, target, file) != primitives.chosen(now, target, file)
        }
        if stale:
            raise _CalleesChanged(stale)
    return now


def _link_pass2(
    irs: list[FileIR],
    db_path: Path,
    options: BuildOptions,
    discovered: list[DiscoveredFile] | None,
    incremental: bool,
    dirty_files: set[str] | None,
    report: BuildReport,
    root: Path | None = None,
    reordered: bool = False,
    check_only: bool = False,
) -> tuple[nx.MultiDiGraph, list[RefRecord]]:
    """:func:`_link_changed`, and a full link where that turns out to have a
    hierarchical name to resolve (#571)."""
    held = len(report.warnings)
    try:
        return _link_changed(
            irs,
            db_path,
            options,
            discovered,
            incremental,
            dirty_files,
            report,
            root,
            reordered,
            check_only,
        )
    except NamesElsewhere:
        del report.warnings[held:]
        report.incremental_link = report.bounded_link = False
        report.affected_srcs = set()
        report.incremental_link_skipped = "a changed file has a hierarchical name"
        return link_graph(
            irs,
            warnings=report.warnings,
            root=root,
            tops=options.top,
            hierarchy_separator=options.hierarchy_separator,
        )


def _link_changed(
    irs: list[FileIR],
    db_path: Path,
    options: BuildOptions,
    discovered: list[DiscoveredFile] | None,
    incremental: bool,
    dirty_files: set[str] | None,
    report: BuildReport,
    root: Path | None = None,
    reordered: bool = False,
    check_only: bool = False,
) -> tuple[nx.MultiDiGraph, list[RefRecord]]:
    """Pass-2 link, incrementally when safe (#64).

    An incremental ``update`` re-resolves only the dirty closure plus its
    resolution neighborhood and reuses the prior graph's edges for the rest;
    anything the SV MVP doesn't model (VHDL, binds/config, enrichment, an edit of a
    package with variables, #573, a hierarchical name to resolve, #571, a port of an
    interface behind another port, #542) falls back to a full ``link_graph`` over
    the same (parse-incremental) IRs. So does a filelist that compiles the files in
    another order (*reordered*, #581), as the first or the last of several
    like-named things counts in many places. *root*
    is threaded to the linker for in-tree absolute file-ref canonicalization (#164).
    """
    if not incremental or dirty_files is None:
        return link_graph(
            irs,
            warnings=report.warnings,
            root=root,
            tops=options.top,
            hierarchy_separator=options.hierarchy_separator,
        )
    has_vhdl = any(f.language is Language.VHDL for f in (discovered or []))
    has_binds = any(ref.edge_kind is EdgeKind.BINDS for ir in irs for ref in ir.unresolved_refs)
    reason = incremental_link_safe(options.enrich, has_vhdl, has_binds)
    if reason is None and reordered:
        reason = "the filelist compiles the files in another order"
    if reason is None:
        store = SqliteStore(db_path)
        prior_ref_index = store.load_ref_index()
        # Every IR is at hand here, so the #512 ids are as a full link makes them.
        irs = split_header_copies(irs)
        if any(r.edge_kind is EdgeKind.BINDS for r in prior_ref_index):
            reason = "bind/configuration directives not supported yet"
        else:
            with store._connect() as conn:
                if package_nets_edited(conn, irs, dirty_files):
                    reason = "a changed file declares variables of a package"
                elif package_constants_edited(conn, irs, dirty_files):
                    reason = "a changed file declares other constants of a package"
                elif named_units_edited(conn, irs, dirty_files, prior_ref_index):
                    reason = "a hierarchical name leads through a unit of a changed file"
                elif bus_ports_edited(conn, irs, dirty_files):
                    reason = "a port behind another one may be of an interface"
    if reason is None:
        if options.bounded_link:
            with store._connect() as conn:
                stale = stale_units(
                    irs, dirty_files, stored_modules(conn), functools.partial(stored_ids, conn)
                )
            if stale:
                raise _HeaderUnitsChanged(stale)
            if check_only:
                raise _CheckedOnly(report)
            # #119: re-resolve the dirty closure straight from SQLite, never
            # loading the whole prior graph. changed_target_names is computed
            # from the DB (not a materialised graph) to keep the path bounded.
            changed = changed_target_names_bounded(db_path, irs, dirty_files)
            changed |= _stub_modules(store, prior_ref_index, irs, dirty_files)  # #836
            # A re-parsed unit's srcs are re-spliced whole: as an affected src
            # its pass-1 edges would be hydrated from the DB a second time.
            affected = {
                src
                for file, src, _ in affected_clean_refs(prior_ref_index, changed)
                if file not in dirty_files
            }
            affected |= _script_live(store, prior_ref_index, irs, dirty_files, discovered, root)[0]
            affected |= shared_ref_srcs(prior_ref_index, irs, dirty_files)
            with store._connect() as conn:
                affected |= reparameterized_arrays(conn, irs, dirty_files)
            report.incremental_link = True
            report.bounded_link = True
            report.affected_srcs = affected
            # Every IR is at hand here: the #446 plan is made in the link.
            graph, ref_records = link_incremental_bounded(
                db_path,
                irs,
                dirty_files,
                affected,
                warnings=report.warnings,
                root=root,
                hierarchy_separator=options.hierarchy_separator,
            )
            report.refs_total = len(ref_records)
            report.refs_reresolved = sum(
                1 for r in ref_records if r.file in dirty_files or r.src_id in affected
            )
            return graph, ref_records
        else:
            prior_graph, _, _ = store.load()
            modules = [
                (node_id, data["name"])
                for node_id, data in prior_graph.nodes(data=True)
                if data["kind"] in MODULE_KINDS and data.get("unit")
            ]
            stale = stale_units(irs, dirty_files, modules, lambda _ids: prior_graph)
            if stale:
                raise _HeaderUnitsChanged(stale)
            if check_only:
                raise _CheckedOnly(report)
            changed = changed_target_names(prior_graph, irs, dirty_files)
            changed |= stub_modules_instantiated(  # #836
                prior_ref_index, irs, dirty_files, prior_graph.has_node
            )
            affected = {src for _, src, _ in affected_clean_refs(prior_ref_index, changed)}
            affected |= _script_live(store, prior_ref_index, irs, dirty_files, discovered, root)[0]
            affected |= shared_ref_srcs(prior_ref_index, irs, dirty_files)
            with store._connect() as conn:
                affected |= reparameterized_arrays(conn, irs, dirty_files)
            report.incremental_link = True
            report.affected_srcs = affected
            graph, ref_records = link_incremental(
                irs,
                prior_graph,
                dirty_files,
                affected,
                warnings=report.warnings,
                root=root,
                hierarchy_separator=options.hierarchy_separator,
            )
            # Re-apply the design-wide SDC create_clock upgrade (#90). Every
            # previously upgraded src was re-resolved above, so this both upgrades
            # newly backed edges and leaves no-longer-backed ones un-upgraded; the
            # srcs it touches join the scoped write (affected_srcs is a superset
            # of the srcs whose edges may differ from the stored build).
            report.affected_srcs = affected | apply_sdc_clock_evidence(graph, options.top)
            # Telemetry: refs re-resolved this run vs total (the #64 scoping
            # invariant). Mirrors link_incremental's own live-ref condition.
            report.refs_total = len(ref_records)
            report.refs_reresolved = sum(
                1 for r in ref_records if r.file in dirty_files or r.src_id in affected
            )
            return graph, ref_records
    report.incremental_link_skipped = reason
    if check_only:
        raise _CheckedOnly(report)
    return link_graph(
        irs,
        warnings=report.warnings,
        root=root,
        tops=options.top,
        hierarchy_separator=options.hierarchy_separator,
    )


def _stub_modules(
    store: SqliteStore,
    ref_index: Iterable[RefRecord],
    irs: list[FileIR],
    dirty_files: set[str],
) -> set[tuple[NodeKind, str]]:
    """:func:`stub_modules_instantiated` over the stored nodes (#836)."""
    with store._connect() as conn:

        def has_node(node_id: str) -> bool:
            row = conn.execute("SELECT 1 FROM nodes WHERE id = ?", (node_id,)).fetchone()
            return row is not None

        return stub_modules_instantiated(ref_index, irs, dirty_files, has_node)


def _script_live(
    store: SqliteStore,
    prior_ref_index: list[RefRecord],
    irs: list[FileIR],
    dirty_files: set[str],
    discovered: list[DiscoveredFile] | None,
    root: Path | None,
) -> tuple[set[str], set[str]]:
    """``(srcs, clean files)`` the incremental link re-resolves on every update
    because flow scripts / cocotb tests depend on them across files (#90).

    See :func:`hdl_kgraph.incremental.always_live_srcs`: every ref src in a
    script unit, the generated FILE nodes a Perl ``GENERATED_FROM`` ref targets
    (stored and fresh), and every CLOCKED_BY src an SDC ``create_clock``
    upgraded (only a re-resolve recovers its un-upgraded confidence).
    """
    script_files = {
        f.relpath
        for f in (discovered or [])
        if f.language in SCRIPT_LANGUAGES and f.skipped_reason is None
    }
    generated = [r.target_name for r in prior_ref_index if r.edge_kind is EdgeKind.GENERATED_FROM]
    generated += [
        ref.target_name
        for ir in irs
        if ir.path in dirty_files
        for ref in ir.unresolved_refs
        if ref.edge_kind is EdgeKind.GENERATED_FROM
    ]
    return always_live_srcs(
        prior_ref_index,
        script_files,
        (canonical_file_target(t, root) for t in generated),
        store.load_script_dependent_srcs(SDC_CLOCK_EVIDENCE),
        dirty_files,
    )


def _refresh_sdc_clock_evidence_from_db(store: SqliteStore, tops: Iterable[str] = ()) -> None:
    """After a bounded-link scoped write, re-apply the SDC ``create_clock``
    CLOCKED_BY upgrade design-wide out-of-core (#90) — the partial graph cannot
    run the whole-design alias analysis :func:`apply_sdc_clock_evidence` needs.
    *tops* (the configured tops) decide the SDC guards (#295)."""
    from hdl_kgraph.storage.summaries import sdc_clock_evidence_sql

    with store._connect() as conn:
        store._check_version(conn)
        updates = sdc_clock_evidence_sql(conn, tops)
    store.apply_edge_updates(updates)


class _SelectiveLinkUnavailable(Exception):
    """The bounded selective-decode path cannot link this update (bind/config
    directives force a full re-link, which needs every unit's IR). ``run_update``
    catches it and retries with the legacy full-decode path."""


def _replay_macros_only(
    relpath: str,
    lite: tuple[str, str, str],
    preprocessor: Preprocessor,
    processed: set[str],
    consumed: set[str],
) -> None:
    """Replay a clean SV unit's macro events into the shared table — the only
    thing a clean, non-affected unit contributes to a bounded re-link (#119), so
    its large IR blob is never decoded. Mirrors the macro half of ``_reuse_unit``.

    A corrupt stored row raises :class:`_SelectiveLinkUnavailable` so ``run_update``
    retries on the full-decode path, where ``_reuse_unit`` re-parses it fresh (the
    selective path cannot re-parse a clean unit, having decoded only its macros)."""
    try:
        events = ir_codec.macro_events_from_json(lite[0])
        included = set(json.loads(lite[1]))
    except (KeyError, TypeError, ValueError) as exc:
        raise _SelectiveLinkUnavailable from exc
    for event in events:
        preprocessor.macros.apply(event)
    processed.add(relpath)
    consumed |= included - processed


def _selective_link(
    db_path: Path,
    irs: list[FileIR],
    dirty_files: set[str],
    discovered: list[DiscoveredFile],
    clean_set: set[str],
    report: BuildReport,
    root: Path | None = None,
    *,
    hierarchy_separator: str = "/",
    included: Mapping[str, Iterable[str]] | None = None,
    udps: primitives.Primitives | None = None,
    check_only: bool = False,
) -> tuple[nx.MultiDiGraph, list[RefRecord]]:
    """Bounded re-link for the selective-decode path: decode only the *affected*
    clean units' IRs (the rest were macro-replayed only), then re-resolve the
    dirty closure straight from SQLite. Raises :class:`_SelectiveLinkUnavailable`
    when bind/configuration directives, an edit of a package with variables (#573)
    or of which constants it has (#587), a hierarchical name to resolve (#571) or a
    port of an interface (#542) force a full re-link (which would need every unit's
    IR). *included* lists the headers each clean unit splices, for the #446
    provenance plan, and *udps* the design's primitives (#629)."""
    store = SqliteStore(db_path)
    prior_ref_index = store.load_ref_index()
    if any(r.edge_kind is EdgeKind.BINDS for r in prior_ref_index) or any(
        ref.edge_kind is EdgeKind.BINDS for ir in irs for ref in ir.unresolved_refs
    ):
        raise _SelectiveLinkUnavailable
    with store._connect() as conn:
        if (
            package_nets_edited(conn, irs, dirty_files)
            or package_constants_edited(conn, irs, dirty_files)
            or named_units_edited(conn, irs, dirty_files, prior_ref_index)
            or bus_ports_edited(conn, irs, dirty_files)
        ):
            raise _SelectiveLinkUnavailable

    @functools.cache
    def decode(relpath: str) -> FileIR | None:
        stored = store.load_units_for({relpath}).get(relpath)
        if stored is None:
            return None
        try:
            return primitives.expand(ir_codec.ir_from_json(stored.ir), udps or {})
        except (KeyError, TypeError, ValueError) as exc:
            raise _SelectiveLinkUnavailable from exc

    # #512: tell the nodes of a header apart that like-named modules share, in
    # the units parsed now and in each clean one the link takes.
    fresh = [ir for ir in irs if ir.path in dirty_files]
    copies = StoredCopies(db_path, fresh, dirty_files, included or {}, decode)
    stale = copies.stale()
    if stale:
        raise _HeaderUnitsChanged(stale)
    if check_only:
        raise _CheckedOnly(report)
    irs = [copies.rename(ir) if ir.path in dirty_files else ir for ir in irs]

    def clean_ir(relpath: str) -> FileIR | None:
        ir = decode(relpath)
        return None if ir is None else copies.rename(ir)

    changed = changed_target_names_bounded(db_path, irs, dirty_files)
    changed |= _stub_modules(store, prior_ref_index, irs, dirty_files)  # #836
    affected_keys = affected_clean_refs(prior_ref_index, changed)
    live_srcs, live_files = _script_live(store, prior_ref_index, irs, dirty_files, discovered, root)
    # A re-parsed unit's srcs are re-spliced whole, never hydrated as affected.
    affected = {src for file, src, _ in affected_keys if file not in dirty_files} | live_srcs
    affected_files = ({file for file, _, _ in affected_keys} | live_files) & clean_set

    # #446: settle which unit produces each node / pass-1 edge a dirty unit
    # produced before or does now; decoding (only) the clean units that may
    # still splice what a dirty one dropped. The nodes whose refs must then
    # re-resolve join the affected srcs, their units the decoded ones.
    order = {d.relpath: i for i, d in enumerate(discovered)}

    plan, removed = plan_bounded(db_path, irs, dirty_files, order, included, clean_ir)
    extra = plan.restored | set(plan.reowned) | shared_ref_srcs(prior_ref_index, irs, dirty_files)
    with store._connect() as conn:
        extra |= reparameterized_arrays(conn, irs, dirty_files)
    affected |= extra
    affected_files |= {r.file for r in prior_ref_index if r.src_id in extra} & clean_set

    # Decode just the affected clean units (the rest stay undecoded), then merge
    # them back with the dirty IRs in *discovery order*. The bounded linker uses
    # first occurrence across `file_irs` for node ownership / definition dedup, so
    # a clean affected unit that precedes a dirty one must keep that relative order
    # to stay byte-identical to the full-decode path; filelist/synthetic IRs (added
    # to `irs` before this call) stay at the tail as they do there.
    if affected_files:
        missing = affected_files - set(plan.decoded)
        units = store.load_units_for(missing) if missing else {}
        affected_irs: list[FileIR] = [plan.decoded[p] for p in affected_files if p in plan.decoded]
        for relpath in missing:
            stored = units.get(relpath)
            if stored is None:
                # An affected clean row vanished/missed the chunked fetch: bail to
                # the full-decode path, which re-parses it rather than dropping a
                # unit that still needs re-resolution.
                raise _SelectiveLinkUnavailable
            try:
                raw = ir_codec.ir_from_json(stored.ir)
                affected_irs.append(copies.rename(primitives.expand(raw, udps or {})))
            except (KeyError, TypeError, ValueError) as exc:
                raise _SelectiveLinkUnavailable from exc
        unit_irs = [ir for ir in irs if ir.path in dirty_files] + affected_irs
        tail_irs = [ir for ir in irs if ir.path not in dirty_files]
        unit_irs.sort(key=lambda ir: order.get(ir.path, len(discovered)))
        irs = unit_irs + tail_irs

    report.incremental_link = True
    report.bounded_link = True
    report.affected_srcs = affected
    try:
        graph, ref_records = link_incremental_bounded(
            db_path,
            irs,
            dirty_files,
            affected,
            warnings=report.warnings,
            root=root,
            hierarchy_separator=hierarchy_separator,
            plan=plan,
            removed=removed,
        )
    except NamesElsewhere as exc:
        raise _SelectiveLinkUnavailable from exc
    # Telemetry (the #64 scoping invariant). `ref_records` only covers the decoded
    # subset (dirty + affected), so the whole-design total comes from the prior
    # ref index (clean refs survive the scoped write) plus the fresh dirty refs.
    clean_total = sum(1 for r in prior_ref_index if r.file not in dirty_files)
    dirty_total = sum(len(ir.unresolved_refs) for ir in irs if ir.path in dirty_files)
    report.refs_total = clean_total + dirty_total
    report.refs_reresolved = sum(
        1 for r in ref_records if r.file in dirty_files or r.src_id in affected
    )
    return graph, ref_records


def _refresh_test_covers_from_db(store: SqliteStore) -> None:
    """After a bounded-link scoped write, re-derive the whole TEST_COVERS edge set
    out-of-core (the partial graph can't run the whole-graph derivation) and
    reconcile it into the DB — byte-identically to a full ``build``."""
    from hdl_kgraph.storage.summaries import test_covers_sql

    with store._connect() as conn:
        store._check_version(conn)
        edges = test_covers_sql(conn)
    store.replace_test_covers(edges)


def _refresh_summaries_and_counts_from_db(
    store: SqliteStore, report: BuildReport, options: BuildOptions
) -> None:
    """After a bounded-link scoped write, recompute the whole-design summaries
    out-of-core (M12.5 SQL scans) from the now-current DB and read back the graph
    counts — the bounded path never had the whole graph in memory to do either.

    Everything read here must be a ``nodes`` / ``edges`` row or part of
    :func:`summary_inputs`: an ``update`` that changes neither keeps the stored
    summaries (#454)."""
    from hdl_kgraph.storage.subsystems_sql import subsystem_summary_sql
    from hdl_kgraph.storage.summaries import (
        SharedViews,
        clock_summary_sql,
        power_summary_sql,
        protocol_summary_sql,
        uvm_summary_sql,
    )

    with store._connect() as conn:
        store._check_version(conn)
        views = SharedViews(conn)
        summaries = {
            "clock_domains": json.dumps(
                clock_summary_sql(
                    conn,
                    options.top,
                    options.static,
                    options.same_clock,
                    options.async_groups,
                    views,
                    reset_reads=options.reset_reads,
                    quasi_static=list(options.quasi_static),
                    clock_cells=clock_cells_of(options),
                    implies=implies_of(options),
                )
            ),
            "power_domains": json.dumps(power_summary_sql(conn)),
            "protocols": json.dumps(protocol_summary_sql(conn)),
            "subsystems": json.dumps(subsystem_summary_sql(conn, views)),
            "uvm_topology": json.dumps(uvm_summary_sql(conn)),
        }
    store.save_summaries(summaries, summary_inputs(options))
    report.node_count, report.edge_count, report.unresolved_count = store.graph_counts()


def _execute(
    root: Path,
    db_path: Path | None,
    options: BuildOptions,
    inputs: _Inputs | None = None,
    reuse: dict[str, StoredUnit] | None = None,
    discovered: list[DiscoveredFile] | None = None,
    prior_warnings: dict[str, list[str]] | None = None,
    progress: ProgressFn | None = None,
    tick: TickFn | None = None,
    incremental: bool = False,
    dirty_files: set[str] | None = None,
    macro_lite: dict[str, tuple[str, str, str]] | None = None,
    prior_errors: dict[str, tuple[int, list[str]]] | None = None,
    include_order: list[str] | None = None,
    reordered: bool = False,
    check_only: bool = False,
) -> BuildReport:
    """One pipeline run; units named in *reuse* re-link from their stored IR.

    *prior_warnings* carries the previous build's per-file preprocessor
    warnings for reused units (their preprocessor never re-runs).

    When *incremental* is set (an ``update`` over an existing, schema-matched
    database), persistence writes only the changed rows via
    :meth:`SqliteStore.save_incremental`; otherwise the whole graph is
    rewritten via :meth:`SqliteStore.save`.

    A caller that passes *discovered* passes it in compile order, with
    *include_order* the files :func:`_include_order` moved. *reordered*: a
    filelist gives another order than the stored build's (#581). *check_only*
    (:func:`preview_update`) ends in :class:`_CheckedOnly`, and writes nothing.
    """
    progress = progress if progress is not None else lambda _line: None
    tick = tick if tick is not None else lambda _done, _total: None
    root = root.resolve()
    base = root.parent if root.is_file() else root
    db_path = db_path if db_path is not None else default_db_path(base)
    # Read now and kept for the process: sources installed while this runs are not
    # the ones that run (#526).
    tool = _tool_fingerprint()
    report = BuildReport(root=root, db_path=db_path)
    report.warnings.extend(options.warnings)
    max_kb = (
        options.max_file_size_kb
        if options.max_file_size_kb is not None
        else DEFAULT_MAX_FILE_SIZE_KB
    )
    reuse = reuse or {}
    # Selective decode (#119): clean units are macro-replayed only (no IR decode);
    # the bounded re-link decodes just the affected ones. `clean_set` is the set of
    # unchanged units either way.
    selective = macro_lite is not None
    clean_set = set(macro_lite) if macro_lite is not None else set(reuse)

    # -- inputs: filelists, defines, include dirs -----------------------------
    if inputs is None:
        progress("resolving build inputs (filelists, defines, incdirs)")
        inputs = _resolve_inputs(options, base)
    report.warnings.extend(inputs.warnings)
    report.filelists_read = inputs.filelists_read
    report.incdirs = [str(d) for d in inputs.incdirs]

    # -- file set --------------------------------------------------------------
    if discovered is None:
        progress(f"discovering source files under {root}")
        _t0 = time.perf_counter()
        discovered = _discover(root, base, options, inputs, max_kb)
        discovered, include_order = _include_order(discovered, base, options, inputs)
        report.discover_s = time.perf_counter() - _t0

    # Auto-discovered `include search dirs: every source directory in the tree,
    # so a header/define file resolves without an explicit ``-I``. Explicit
    # incdirs still win (searched first); see Preprocessor._resolve_include.
    auto_incdirs = source_dirs(discovered, base) if options.auto_incdirs else []
    report.auto_incdir_count = len(auto_incdirs)

    # -- pass 0 + pass 1, in compile order --------------------------------------
    report.both_branches = not inputs.defines
    preprocessor = Preprocessor(
        base=base,
        incdirs=inputs.incdirs,
        auto_incdirs=auto_incdirs,
        macros=MacroTable(inputs.defines),
        branch_mode="both" if report.both_branches else "select",
    )
    irs: list[FileIR] = []
    units: dict[str, StoredUnit] = {}
    files_meta: list[FileMeta] = []
    macro_keys: set[tuple[str, str, int]] = set()
    processed: set[str] = set()  # units preprocessed standalone so far
    consumed: set[str] = set()  # spliced into an earlier unit -> skip standalone
    vhdl_file_libs: dict[str, str] = {}  # relpath -> library name
    # SV units a package task of another file may resolve in (#284).
    task_callers: list[tuple[int, str, PreprocessedFile]] = []

    def finalize(entry: _PendingUnit) -> None:
        """Per-unit accounting, called strictly in discovery order."""
        found = entry.found
        try:
            ir = entry.result()
        except Exception as exc:  # noqa: BLE001 — isolate any worker failure
            # A parser-worker crash (e.g. a BrokenProcessPool from a segfaulting
            # or OOM-killed child) or an unexpected task error is isolated to its
            # unit: record it and continue so the rest of the build still produces
            # a partial graph rather than aborting wholesale (#65).
            detail = f"{type(exc).__name__}: {exc}"
            report.worker_failures += 1
            report.error_files += 1
            report.parse_error_count += 1
            report.file_errors[found.relpath] = 1
            report.file_error_details[found.relpath] = [f"parser worker failed: {detail}"]
            report.warnings.append(
                f"parser worker failed on {found.relpath} ({detail}); unit skipped"
            )
            files_meta.append(
                FileMeta(
                    path=found.relpath,
                    language=found.language,
                    content_hash=found.content_hash,
                    size_bytes=found.size_bytes,
                    parse_error_count=1,
                    parse_errors=[f"parser worker failed: {detail}"],
                )
            )
            return
        file_warnings: list[str] = []
        if entry.reused:
            report.reused_files += 1
            # The preprocessor does not re-run for reused units; carry their
            # previous build's warnings forward.
            file_warnings = list((prior_warnings or {}).get(found.relpath, []))
            if found.language is Language.VHDL:
                report.vhdl_files += 1
            units[found.relpath] = reuse[found.relpath]
        elif found.language is Language.VHDL:
            report.vhdl_files += 1
            units[found.relpath] = StoredUnit(
                ir=ir_codec.ir_to_json(ir), macro_events="[]", included="[]"
            )
            file_warnings = list(ir.warnings)  # an object alias it cannot follow (#691)
        elif found.language in (
            Language.C,
            Language.CPP,
            Language.PYTHON,
            Language.TCL,
            Language.PERL,
            Language.SLN,
        ):
            # C/C++ (DPI-C), Python (cocotb), and SDC/XDC (M10) have no
            # preprocessor pass; store the IR directly, like VHDL. An SDC
            # file's control-flow warning (#264) is reported like a
            # preprocessor warning.
            units[found.relpath] = StoredUnit(
                ir=ir_codec.ir_to_json(ir), macro_events="[]", included="[]"
            )
            file_warnings = list(ir.warnings)
        else:
            pp = entry.pp
            assert pp is not None
            if ir.parse_error_count and entry.select_macros is not None:
                ir, pp = _select_fallback(found, ir, pp, preprocessor, entry.select_macros)
            # One emitter per unit keeps each stored IR self-contained; the
            # linker dedupes repeats across units by first occurrence.
            PreprocEmitter().emit(pp, ir)
            report.includes_resolved += sum(1 for ev in pp.includes if ev.resolved is not None)
            report.includes_unresolved += sum(1 for ev in pp.includes if ev.resolved is None)
            file_warnings = [*pp.warnings, *ir.warnings]
            if _ir_task_calls(ir):
                task_callers.append((len(irs), found.relpath, pp))
            macro_keys.update((d.file, d.name, d.line) for d in pp.macro_defs)
            units[found.relpath] = StoredUnit(
                ir=ir_codec.ir_to_json(ir),
                macro_events=ir_codec.macro_events_to_json(pp.macro_events),
                included=json.dumps(sorted(pp.included_relpaths)),
                macro_deps=pp.macro_deps_json(),
            )
        irs.append(ir)
        report.parsed_files += 1
        if ir.parse_error_count:
            report.error_files += 1
            report.parse_error_count += ir.parse_error_count
            report.file_errors[found.relpath] = ir.parse_error_count
            report.file_error_details[found.relpath] = list(ir.parse_errors)
        report.preproc_warnings.extend(file_warnings)
        report.preproc_warning_count += len(file_warnings)
        files_meta.append(
            FileMeta(
                path=found.relpath,
                language=found.language,
                content_hash=found.content_hash,
                size_bytes=found.size_bytes,
                parse_error_count=ir.parse_error_count,
                warnings=file_warnings,
                parse_errors=list(ir.parse_errors),
            )
        )

    fresh = [f for f in discovered if f.skipped_reason is None and f.relpath not in clean_set]
    jobs = _effective_jobs(options, len(fresh), sum(f.size_bytes for f in fresh))
    progress(
        f"pass 0+1: preprocessing and parsing {len(discovered)} file(s)"
        + (f" ({jobs} parse workers)" if jobs > 1 else "")
    )
    # Pass 0 streams parse tasks to the pool as it expands each unit; results
    # are drained in discovery order (the linker dedupes by first occurrence,
    # so `irs` order must match a serial build) which also bounds how many
    # expanded texts stay in memory at once.
    pending: deque[_PendingUnit] = deque()
    _t_parse = time.perf_counter()
    with contextlib.ExitStack() as stack:
        executor = stack.enter_context(ProcessPoolExecutor(max_workers=jobs)) if jobs > 1 else None
        for index, found in enumerate(discovered, start=1):
            # Skipped/reused files advance the counter too: it always reaches total.
            tick(index, len(discovered))
            skipped_reason = found.skipped_reason
            if skipped_reason is None and found.relpath in consumed:
                skipped_reason = "included"
                if found.relpath in clean_set:
                    # A stored unit an earlier unit now splices (#446): its own
                    # nodes go, as a removed unit's would.
                    _late_dirty(report, dirty_files, clean_set, found.relpath, "now included")
            if skipped_reason is not None:
                report.skipped[skipped_reason] = report.skipped.get(skipped_reason, 0) + 1
                files_meta.append(
                    FileMeta(
                        path=found.relpath,
                        language=found.language,
                        content_hash=found.content_hash,
                        size_bytes=found.size_bytes,
                        skipped_reason=skipped_reason,
                    )
                )
                continue
            if macro_lite is not None and found.relpath in clean_set:
                stale = preprocessor.macros.stale_dependency(macro_lite[found.relpath][2])
                if stale is not None:
                    _late_dirty(report, dirty_files, clean_set, found.relpath, stale)
            if macro_lite is not None and found.relpath in clean_set:
                # Clean unit on the bounded path: replay its macros into the shared
                # table (compile-order prerequisite for dirty re-parses) but do NOT
                # decode its IR. It is counted as reused; its files/file_irs rows are
                # preserved by the scoped write. The affected ones are decoded later.
                _replay_macros_only(
                    found.relpath, macro_lite[found.relpath], preprocessor, processed, consumed
                )
                report.reused_files += 1
                report.parsed_files += 1
                # The preprocessor does not re-run for clean units; carry their
                # previous build's warnings forward (their files rows are preserved
                # by the scoped write, so this keeps the report consistent with it).
                clean_warnings = list((prior_warnings or {}).get(found.relpath, []))
                report.preproc_warnings.extend(clean_warnings)
                report.preproc_warning_count += len(clean_warnings)
                # Likewise carry forward the stored parse-error telemetry (it lives
                # in the un-decoded IR / preserved files row, not re-derived here).
                err_count, err_details = (prior_errors or {}).get(found.relpath, (0, []))
                if err_count:
                    report.error_files += 1
                    report.parse_error_count += err_count
                    report.file_errors[found.relpath] = err_count
                    report.file_error_details[found.relpath] = list(err_details)
                continue
            ir = None
            if not selective and found.relpath in clean_set:
                stored = reuse[found.relpath]
                stale = preprocessor.macros.stale_dependency(stored.macro_deps)
                if stale is not None:
                    _late_dirty(report, dirty_files, clean_set, found.relpath, stale)
                else:
                    ir = _reuse_unit(found, reuse, preprocessor, processed, consumed)
                    if ir is None:
                        _late_dirty(report, dirty_files, clean_set, found.relpath, "unreadable")
            elif dirty_files is not None and found.relpath not in dirty_files:
                # Parsed fresh though not dirty: it was spliced into an earlier
                # unit before and is not any more (#446).
                _late_dirty(report, dirty_files, clean_set, found.relpath, "no longer included")
            if ir is not None:
                if found.language is Language.VHDL:
                    vhdl_file_libs[found.relpath] = _library_for(found.path, options.vhdl_libraries)
                pending.append(_PendingUnit(found=found, ir=ir, reused=True))
            elif found.language is Language.VHDL:
                # VHDL has no SV preprocessor pass; route by configured library.
                library = _library_for(found.path, options.vhdl_libraries)
                vhdl_file_libs[found.relpath] = library
                text = found.path.read_text(errors="replace")
                if executor is None:
                    pending.append(
                        _PendingUnit(
                            found=found,
                            thunk=functools.partial(_parse_vhdl_task, found.relpath, text, library),
                        )
                    )
                else:
                    pending.append(
                        _PendingUnit(
                            found=found,
                            future=executor.submit(_parse_vhdl_task, found.relpath, text, library),
                        )
                    )
            elif found.language in (Language.C, Language.CPP):
                # C/C++ have no SV preprocessor pass (M8 DPI-C boundary): route
                # the raw text to the C-family parser, like VHDL.
                task = _parse_cpp_task if found.language is Language.CPP else _parse_c_task
                text = found.path.read_text(errors="replace")
                if executor is None:
                    pending.append(
                        _PendingUnit(
                            found=found, thunk=functools.partial(task, found.relpath, text)
                        )
                    )
                else:
                    pending.append(
                        _PendingUnit(found=found, future=executor.submit(task, found.relpath, text))
                    )
            elif found.language is Language.PYTHON:
                # cocotb testbenches (M8): no preprocessor; the configured top
                # modules resolve the DUT (else the parser's filename heuristic).
                tops = list(options.top)
                text = found.path.read_text(errors="replace")
                if executor is None:
                    pending.append(
                        _PendingUnit(
                            found=found,
                            thunk=functools.partial(_parse_python_task, found.relpath, text, tops),
                        )
                    )
                else:
                    pending.append(
                        _PendingUnit(
                            found=found,
                            future=executor.submit(_parse_python_task, found.relpath, text, tops),
                        )
                    )
            elif found.language is Language.TCL:
                # SDC/XDC constraints, UPF power intent, and Tcl flow scripts
                # (M10): no preprocessor; the raw text is routed by suffix
                # (``.upf`` → UPF, ``.tcl`` → flow script, else SDC), like C/VHDL.
                text = found.path.read_text(errors="replace")
                if executor is None:
                    pending.append(
                        _PendingUnit(
                            found=found,
                            thunk=functools.partial(_parse_tcl_task, found.relpath, text),
                        )
                    )
                else:
                    pending.append(
                        _PendingUnit(
                            found=found,
                            future=executor.submit(_parse_tcl_task, found.relpath, text),
                        )
                    )
            elif found.language is Language.PERL:
                # Perl codegen scripts (M10): no preprocessor; the raw text goes
                # to the regex-scan PerlParser, like C/VHDL/TCL.
                text = found.path.read_text(errors="replace")
                if executor is None:
                    pending.append(
                        _PendingUnit(
                            found=found,
                            thunk=functools.partial(_parse_perl_task, found.relpath, text),
                        )
                    )
                else:
                    pending.append(
                        _PendingUnit(
                            found=found,
                            future=executor.submit(_parse_perl_task, found.relpath, text),
                        )
                    )
            elif found.language is Language.SLN:
                # Cadence Perspec SLN (M10): no preprocessor; the raw text goes
                # to the regex-scan SlnParser, like Perl/TCL.
                text = found.path.read_text(errors="replace")
                if executor is None:
                    pending.append(
                        _PendingUnit(
                            found=found,
                            thunk=functools.partial(_parse_sln_task, found.relpath, text),
                        )
                    )
                else:
                    pending.append(
                        _PendingUnit(
                            found=found,
                            future=executor.submit(_parse_sln_task, found.relpath, text),
                        )
                    )
            elif found.language not in (Language.SYSTEMVERILOG, Language.VERILOG):
                # A suffix that reached discovery but has no pass-1 dispatch
                # branch (a not-yet-implemented backend wired into SUFFIXES
                # without a handler): skip-with-warning rather than silently
                # mis-parsing it as SystemVerilog. See issue #77.
                report.skipped["unsupported"] = report.skipped.get("unsupported", 0) + 1
                report.warnings.append(
                    f"no pass-1 parser for {found.relpath} ({found.language.value}); skipped"
                )
                files_meta.append(
                    FileMeta(
                        path=found.relpath,
                        language=found.language,
                        content_hash=found.content_hash,
                        size_bytes=found.size_bytes,
                        skipped_reason="unsupported",
                    )
                )
                continue
            else:
                pp = preprocessor.preprocess(found.path)
                processed.add(found.relpath)
                consumed |= pp.included_relpaths - processed
                select_macros = (
                    preprocessor.macros.before(pp) if pp.ambiguous_conditionals else None
                )
                if executor is None:
                    pending.append(
                        _PendingUnit(
                            found=found,
                            thunk=functools.partial(
                                _parse_sv_task, found.relpath, pp.text, pp.line_map
                            ),
                            pp=pp,
                            select_macros=select_macros,
                        )
                    )
                else:
                    pending.append(
                        _PendingUnit(
                            found=found,
                            future=executor.submit(
                                _parse_sv_task, found.relpath, pp.text, pp.line_map
                            ),
                            pp=pp,
                            select_macros=select_macros,
                        )
                    )
            while pending and pending[0].ready():
                finalize(pending.popleft())
        if pending:
            progress(f"pass 1: waiting for {len(pending)} parse result(s)")
            while pending:
                finalize(pending.popleft())
    # #284: package task calls across files, once every unit is parsed.
    _resolve_package_tasks(
        irs,
        units,
        task_callers,
        SqliteStore(db_path) if incremental and db_path is not None else None,
        dirty_files,
    )
    # #629: which instances are of a primitive. The stored IRs stay as parsed.
    udps = _resolve_primitives(
        irs,
        SqliteStore(db_path) if incremental and db_path is not None else None,
        dirty_files,
        None
        if macro_lite is None
        else {h for p in clean_set if p in macro_lite for h in _spliced_headers(macro_lite[p])},
    )
    irs = [primitives.expand(ir, udps) for ir in irs] if udps else irs
    report.warnings.extend(primitives.differing(udps))
    report.parse_s = time.perf_counter() - _t_parse
    report.macros_defined = len(macro_keys)

    # Nothing parseable: the CLI treats this as an error, so leave any
    # previously built database untouched instead of overwriting it with an
    # empty graph.
    if report.parsed_files == 0:
        return report

    # FILELIST nodes/edges last, so parser-emitted FILE nodes win the
    # linker's first-occurrence dedupe over the filelist's minimal stubs.
    seen_meta: set[Path] = set()
    for fl in inputs.filelists:
        irs.extend(filelist_irs(fl, base))
        files_meta.extend(_filelist_meta(fl, base, seen_meta))
    if vhdl_file_libs:
        irs.append(_library_ir(vhdl_file_libs, options.vhdl_libraries))
    elif dirty_files is not None:
        # The last VHDL file may be gone, and its library with it (#595).
        dirty_files = dirty_files | {_VHDL_LIBRARIES}

    progress(f"pass 2: linking {len(irs)} unit(s) into the graph")
    _t_link = time.perf_counter()
    if selective:
        assert db_path is not None and dirty_files is not None  # update path only
        assert macro_lite is not None
        spliced = {p: _spliced_headers(macro_lite[p]) for p in clean_set}
        # The dirty closure holds the includers of every changed file, but not
        # of one that this run found to be dirty.
        includers = {
            path: f"includes {min(dirty_files.intersection(headers))}"
            for path, headers in spliced.items()
            if not dirty_files.isdisjoint(headers)
        }
        if includers:
            raise _HeaderUnitsChanged(includers)
        graph, ref_records = _selective_link(
            db_path,
            irs,
            dirty_files,
            discovered,
            clean_set,
            report,
            root=base,
            hierarchy_separator=options.hierarchy_separator,
            included=spliced,
            udps=udps,
            check_only=check_only,
        )
    else:
        graph, ref_records = _link_pass2(
            irs,
            db_path,
            options,
            discovered,
            incremental,
            dirty_files,
            report,
            root=base,
            reordered=reordered,
            check_only=check_only,
        )
    report.link_s = time.perf_counter() - _t_link
    if not report.bounded_link:
        # The bounded link returns a *partial* graph (delta only), so its
        # number_of_nodes/edges would be wrong — those counts are read from the
        # DB after the scoped write below instead.
        report.node_count = graph.number_of_nodes()
        report.edge_count = graph.number_of_edges()
        report.unresolved_count = sum(
            1 for _, data in graph.nodes(data=True) if data["attrs"].get("unresolved")
        )

    # -- pass 3 (M7): opt-in native-frontend enrichment ------------------------
    discrepancies: list[Discrepancy] = []
    if options.enrich:
        # The compilation-unit set, not the raw discovery: a header spliced
        # into an earlier unit (``consumed``) must not also be handed to the
        # native frontend as a standalone top, or it double-defines its
        # contents and breaks elaboration.
        enrich_files = [
            f.path
            for f in discovered
            if f.skipped_reason is None
            and f.relpath not in consumed
            and f.language in (Language.VERILOG, Language.SYSTEMVERILOG, Language.VHDL)
        ]
        _t_enrich = time.perf_counter()
        discrepancies = _enrich(
            graph, base, options, inputs, enrich_files, vhdl_file_libs, report, progress
        )
        report.enrich_s = time.perf_counter() - _t_enrich
        report.node_count = graph.number_of_nodes()
        report.edge_count = graph.number_of_edges()

    progress(f"writing {db_path}")
    _t_persist = time.perf_counter()
    store = SqliteStore(db_path)
    # Whole-design summaries (clock domains, UVM topology) cannot be answered
    # from a bounded subgraph, so compute them once here — the graph is already
    # in memory — and persist them for the MCP server to read without a load.
    # The bounded-link path has only a partial graph in memory, so it defers the
    # summaries: they are recomputed from the written DB via the SQL-native scans
    # below (summaries=None tells save_incremental to leave the table untouched).
    # Nor are they computed where the link gave the stored rows (#817).

    def summaries_of_graph() -> dict[str, str]:
        built = build_summaries(
            graph,
            options.top,
            options.static,
            options.same_clock,
            options.async_groups,
            **summary_settings(options),
        )
        return {name: json.dumps(payload) for name, payload in built.items()}

    inputs_key = summary_inputs(options)
    summaries: dict[str, str] | None = None
    if not report.bounded_link and not (incremental and store.holds(graph, inputs_key)):
        summaries = summaries_of_graph()
    opts_hash = options_hash(base, options, inputs)
    if incremental:
        # Scope the delta write to the dirty closure only when the link was
        # incremental — a full re-link fallback can touch any clean edge, so
        # leaving the scope sets None makes save_incremental diff the whole graph.
        scoped = report.incremental_link and dirty_files is not None
        # #446: until every step below succeeded, the database is not current
        # (the files rows carry the new hashes once the delta commits).
        if db_path.is_file():  # else set_meta would create an empty one
            store.set_meta(UPDATE_PENDING_META, "1")
        store.save_incremental(
            graph,
            files_meta,
            root=base,
            units=units,
            options_hash=opts_hash,
            discrepancies=discrepancies,
            ref_records=ref_records,
            summaries=summaries,
            touched_files=dirty_files if scoped else None,
            affected_srcs=report.affected_srcs if scoped else None,
            summary_inputs=inputs_key,
        )
        # #454: no node or edge changed, nor anything else the steps below
        # read, so what they would compute is what the database holds.
        report.summaries_kept = store.derived_kept
        if scoped and not store.derived_kept:
            # TEST_COVERS edges are cross-file — a clean tb-top / uvm_test src
            # covers DUTs anywhere in the design — so the src-scoped delta write
            # cannot keep them consistent (the bounded path never derives them; the
            # in-memory path derives them in-graph but the scoped write drops the
            # ones whose src is outside the dirty closure). Re-derive the whole set
            # out-of-core and reconcile, for BOTH incremental paths. Runs before the
            # summary/count refresh below so they read the corrected edges.
            _refresh_test_covers_from_db(store)
        if store.derived_kept:
            if report.bounded_link:
                report.node_count, report.edge_count, report.unresolved_count = store.graph_counts()
        elif report.bounded_link:
            # The partial graph never saw the whole-design SDC clock upgrade; apply
            # it to the written DB before the summaries below read CLOCKED_BY.
            _refresh_sdc_clock_evidence_from_db(store, options.top)
            # Now the DB reflects the delta: recompute the whole-design summaries
            # out-of-core (M12.5 SQL scans) and read the graph counts back.
            _refresh_summaries_and_counts_from_db(store, report, options)
        elif summaries is None:  # another process wrote the database since (#817)
            store.save_summaries(summaries_of_graph(), inputs_key)
        else:
            store.mark_summaries_current(inputs_key)
    else:
        store.save(
            graph,
            files_meta,
            root=base,
            units=units,
            options_hash=opts_hash,
            discrepancies=discrepancies,
            ref_records=ref_records,
            summaries=summaries,
            summary_inputs=inputs_key,
        )
    # What wrote it, so an `update` by another tool rebuilds it (#526).
    store.set_meta(TOOL_META, tool)
    # The configured tops, so a clock summary recomputed from this database
    # alone (a reader whose stored summary is missing) prefers them as the
    # build did (#197).
    store.set_meta("top", json.dumps(sorted(options.top)))
    # The `[cdc] static` list (#237), so the SQL fallback ties the same nets
    # and `update` sees a change to it (see `static_meta`).
    store.set_meta("cdc_static", static_meta(options))
    # The `[cdc] same_clock` groups (#248), likewise (see `same_clock_meta`).
    store.set_meta("cdc_same_clock", same_clock_meta(options))
    # The `[cdc] async_groups` mode (#276), likewise (see `async_groups_meta`).
    store.set_meta("cdc_async_groups", async_groups_meta(options))
    # The `[cdc] reset_reads` mode (#820), likewise (see `reset_reads_meta`).
    store.set_meta("cdc_reset_reads", reset_reads_meta(options))
    # The `[cdc] quasi_static` list (#827), likewise (see `quasi_static_meta`).
    store.set_meta("cdc_quasi_static", quasi_static_meta(options))
    # The `[cdc] clock_cells` list (#819), likewise (see `clock_cells_meta`).
    store.set_meta("cdc_clock_cells", clock_cells_meta(options))
    # The `[rdc] implies` pairs (#823), likewise (see `implies_meta`).
    store.set_meta("rdc_implies", implies_meta(options))
    # The files moved after their includers (#443), so `update` re-parses
    # the ones whose position changes.
    store.set_meta(INCLUDE_ORDER_META, json.dumps(include_order or []))
    store.set_meta(FILELIST_ORDER_META, _filelist_order(discovered, inputs))
    # Every stored unit has the ports a parse reads now: `update` rebuilt an
    # older database with any it would read differently (#450, #482, #488), and
    # the signals (#514).
    store.set_meta(PORT_DECLS_META, PORT_DECLS_READING)
    # And #436's extended identifiers, likewise.
    store.set_meta(VHDL_NAMES_META, "as written")
    # And #519's registers.
    store.set_meta(VHDL_REGISTERS_META, "concurrent")
    # And #520's port connections.
    store.set_meta(PORT_EXPRESSIONS_META, "followed")
    # And #476's generate blocks.
    store.set_meta(NET_SCOPES_META, "recorded")
    # And #487's and #508's positional bindings.
    store.set_meta(POSITIONAL_META, POSITIONAL_READING)
    # And #493's macros of skipped branches.
    store.set_meta(MACRO_READING_META, MACRO_READING)
    # And #510's task and function arguments.
    store.set_meta(SUBROUTINE_ARGS_META, SUBROUTINE_ARGS_READING)
    # And #497's modules of a shared header.
    store.set_meta(HEADER_SCOPE_META, "last")
    # And #496's undeclared nets.
    store.set_meta(UNDECLARED_NETS_META, UNDECLARED_NETS)
    # And how crossings are judged (#509, #515): the summaries are of this run, or
    # of one like it (#454).
    store.set_meta(CDC_READING_META, CDC_READING)
    # A tie or same-clock name that matches no net does nothing (#254).
    report.warnings.extend(unmatched_warnings(store))
    report.warnings.extend(header_copy_warnings(store))
    report.warnings.extend(unclear_clock_warnings(store))
    report.warnings.extend(macro_clock_warnings(store))
    if incremental:
        store.delete_meta(UPDATE_PENDING_META)
    report.persist_s = time.perf_counter() - _t_persist
    # Persist content-free build telemetry so `hdl-kgraph review` can report it
    # from a static DB (timings live only in the report otherwise). Best-effort:
    # the build already succeeded and the DB is written, so a telemetry-write
    # failure degrades to a warning rather than failing the build.
    try:
        store.set_meta(
            "build_stats",
            json.dumps(
                {
                    "discover_s": report.discover_s,
                    "parse_s": report.parse_s,
                    "link_s": report.link_s,
                    "enrich_s": report.enrich_s,
                    "persist_s": report.persist_s,
                    "enriched": options.enrich,
                }
            ),
        )
    except Exception as exc:  # noqa: BLE001 — telemetry is non-critical
        report.warnings.append(f"failed to persist build_stats telemetry: {exc}")
    return report


def _enrich(
    graph: nx.MultiDiGraph,
    base: Path,
    options: BuildOptions,
    inputs: _Inputs,
    enrich_files: list[Path],
    vhdl_file_libs: dict[str, str],
    report: BuildReport,
    progress: ProgressFn,
) -> list[Discrepancy]:
    """Run the M7 enrichment pass over the linked graph (mutated in place).

    *enrich_files* is the standalone compilation-unit set (consumed headers
    already excluded by the caller); *vhdl_file_libs* maps each VHDL relpath to
    the library it analyses into, which the GHDL backend needs.
    """
    backends = available_backends(options.enrich_backends or None)
    if not backends:
        report.warnings.append(
            "enrichment requested but no backend is available. Install the SystemVerilog "
            "frontend with: pip install 'hdl-kgraph[enrich]' (VHDL also needs the `ghdl` "
            "system binary; see docs/internals/enrichment.md)."
        )
        return []
    progress(f"pass 3: enriching via {', '.join(b.name for b in backends)}")
    enrich_input = EnrichmentInput(
        files=enrich_files,
        defines=inputs.defines,
        incdirs=inputs.incdirs,
        tops=list(options.top),
        base=base,
        vhdl_libraries=vhdl_file_libs,
    )
    enrich_report = run_enrichment(graph, enrich_input, backends)
    # Reconstruct the delta from the (now mutated) graph's elaboration stamps so
    # the build report and the standalone `enriched` command share one source.
    summary = summarize_enrichment(graph)
    report.enriched = True
    report.enrich_backends = summary.backends or enrich_report.backends
    report.edges_upgraded = summary.edges_upgraded
    report.enrich_nodes_added = summary.nodes_added
    report.enrich_generates_unrolled = summary.generates_unrolled
    report.discrepancy_count = len(enrich_report.discrepancies)
    report.enrich_diagnostics = enrich_report.diagnostics
    report.enrich_phase_s = enrich_report.phase_timings
    report.enrich_phase_counts = enrich_report.phase_counts
    return enrich_report.discrepancies


def _late_dirty(
    report: BuildReport,
    dirty_files: set[str] | None,
    clean_set: set[str],
    relpath: str,
    why: str,
) -> None:
    """Re-parse *relpath* though the dirty closure left it clean (#446)."""
    if dirty_files is None:
        return
    dirty_files.add(relpath)
    clean_set.discard(relpath)
    report.late_reparsed.setdefault(relpath, why)


def _reuse_unit(
    found: DiscoveredFile,
    reuse: dict[str, StoredUnit],
    preprocessor: Preprocessor,
    processed: set[str],
    consumed: set[str],
) -> FileIR | None:
    """Decode *found*'s stored IR (replaying its macro events), or None.

    A corrupt stored row falls back to a fresh parse rather than failing the
    update.
    """
    stored = reuse.get(found.relpath)
    if stored is None:
        return None
    try:
        ir = ir_codec.ir_from_json(stored.ir)
        events = ir_codec.macro_events_from_json(stored.macro_events)
        included: set[str] = set(json.loads(stored.included))
    except (KeyError, TypeError, ValueError):
        return None
    if found.language is not Language.VHDL:
        for event in events:
            preprocessor.macros.apply(event)
        processed.add(found.relpath)
        consumed |= included - processed
    return ir


def run_update(
    root: Path,
    db_path: Path | None = None,
    options: BuildOptions | None = None,
    full: bool = False,
    progress: ProgressFn | None = None,
    tick: TickFn | None = None,
) -> UpdateReport:
    """Incrementally refresh the database after source edits.

    Re-parses changed/added files plus their include/macro dependents
    (removed files seed the closure too), re-links everything from stored
    pass-1 IRs, and rewrites the database. Falls back to a full rebuild when
    the database is missing/incompatible, or the effective build inputs or the
    tool changed.
    """
    return _update(root, db_path, options, full, progress, tick)


def preview_update(
    root: Path, db_path: Path | None = None, options: BuildOptions | None = None
) -> UpdateReport:
    """What :func:`run_update` would parse again (``reparsed``) or why it would
    rebuild (``full_rebuild_reason``), without a write (#536).

    It takes the steps of the update up to the link, as only the text of a changed
    file tells which macros it still defines, and only its parse result which package
    tasks. ``reparsed`` also names the headers in between that are no source files.

    Raises :class:`SchemaVersionError` for an incompatible database.
    """
    return _update(root, db_path, options, check_only=True)


def _update(
    root: Path,
    db_path: Path | None,
    options: BuildOptions | None,
    full: bool = False,
    progress: ProgressFn | None = None,
    tick: TickFn | None = None,
    check_only: bool = False,
) -> UpdateReport:
    """:func:`run_update`, or with *check_only* :func:`preview_update`."""
    started = time.perf_counter()
    options = options if options is not None else BuildOptions()
    root = root.resolve()
    base = root.parent if root.is_file() else root
    db_path = db_path if db_path is not None else default_db_path(base)
    report = UpdateReport(root=root, db_path=db_path)
    max_kb = (
        options.max_file_size_kb
        if options.max_file_size_kb is not None
        else DEFAULT_MAX_FILE_SIZE_KB
    )

    def full_rebuild(reason: str) -> UpdateReport:
        report.full_rebuild_reason = reason
        if check_only:
            return report
        report.build = run_build(root, db_path, options, progress=progress, tick=tick)
        report.elapsed_s = time.perf_counter() - started
        return report

    if full:
        return full_rebuild("forced with --full")
    if not db_path.is_file():
        return full_rebuild("no existing database")
    store = SqliteStore(db_path)
    # Bring an older but in-place-upgradable schema forward (#74) before reading
    # it; an un-migratable database still raises below and falls back to rebuild.
    if not check_only:
        store.migrate()
    try:
        meta = store.load_meta()
        stored_hashes = store.load_file_hashes()
    except SchemaVersionError as exc:
        if check_only:
            raise
        # Not where the database can be read (#525): that is no part of a reason.
        return full_rebuild(exc.reason if isinstance(exc, DatabaseUnreadableError) else str(exc))
    if meta.get("root") != str(base):
        return full_rebuild(f"build root changed (was {meta.get('root')})")
    # This also says that a `[cdc]`-only recompute was cut off, or that two
    # updates overlapped and the derived data may be a mix of both (#454).
    if update_unfinished(meta):
        return full_rebuild("the previous update did not finish")
    if meta.get("options_hash", "").startswith("merged:"):
        # A merged database has no single set of build inputs to diff against;
        # re-link from sources rather than attempt an incremental update.
        return full_rebuild(
            "database was produced by `merge` and does not support incremental update"
        )
    # Before anything can call the database up to date: what it holds is what the
    # other tool read, whether a file changed or not (#526).
    changed_tool = tool_change(meta)
    if changed_tool is not None:
        return full_rebuild(changed_tool)

    inputs = _resolve_inputs(options, base)
    if meta.get("options_hash") != options_hash(base, options, inputs):
        return full_rebuild("build options changed (defines/incdirs/sources/libraries)")

    ports_as_read = meta.get(PORT_DECLS_META)
    if ports_as_read != PORT_DECLS_READING and store.has_untyped_signals():
        # Built before #514: `byte_t q;` has no type, so it counts as one bit and
        # a multi-bit crossing reads as synchronized. Only a re-parse mends that.
        return full_rebuild("database predates signals declared by a type name")
    if ports_as_read not in (PORT_DECLS_READING, "per-branch") and store.has_outdated_ports(
        ports_as_read
    ):
        # A stored unit lacks a port's width, so a multi-bit crossing can read
        # as synchronized, or has the wrong direction, so one can be missing.
        # Only a re-parse mends that.
        if ports_as_read is None:
            # Built before #450: no type on any non-ANSI port, and a SIGNAL of
            # its own for the redeclaration.
            return full_rebuild("database predates typed non-ANSI ports")
        if ports_as_read == "merged":
            # Built before #482: `q` of an ANSI `output reg [7:0] y, q`.
            return full_rebuild("database predates typed continued ANSI ports")
        # Built before #488: a port that continues one of a skipped branch.
        return full_rebuild("database predates ANSI ports continued per `ifdef branch")
    if VHDL_NAMES_META not in meta and store.has_extended_vhdl_names():
        # Built before #436: the stored units hold `\N\` and `\n\` as one
        # lower-case name, so an SDC object naming one can waive the other.
        return full_rebuild("database predates case-sensitive VHDL extended identifiers")

    if (
        POSITIONAL_META not in meta
        and not inputs.defines
        and store.has_conditional_positional_bindings()
    ):
        # Built before #487: a clean instance keeps the edges to the wrong
        # ports, which hides crossings, and a stored unit does not say which
        # positional parameter overrides are of a skipped branch.
        return full_rebuild("database predates positional bindings per `ifdef branch")
    if meta.get(POSITIONAL_META) != POSITIONAL_READING and store.has_positional_connections():
        # Built before #508: a blank took no place, so what stood behind it is
        # bound to the port before its own, which hides crossings, and no stored
        # position tells. Only a re-parse mends that.
        return full_rebuild("database predates blank positional connections")
    macros_as_read = meta.get(MACRO_READING_META)
    if macros_as_read == "per-branch":
        # Built before #511: code behind a `define or `undef of a skipped branch
        # was read with its text, so a flop can be on the wrong clock.
        if not inputs.defines and store.has_macro_events(skipped=True):
            return full_rebuild("database predates macro texts kept per `ifdef branch")
    elif macros_as_read != MACRO_READING and not inputs.defines and store.has_macro_events():
        # A stored unit may lack code behind a test of a macro that only a
        # skipped branch defines, and its events do not tell that macro from
        # one every compile has (#493). Only a re-parse mends that.
        return full_rebuild("database predates macros defined per `ifdef branch")
    if (
        meta.get(SUBROUTINE_ARGS_META) != SUBROUTINE_ARGS_READING
        and not inputs.defines
        and store.has_conditional_subroutines()
    ):
        # Built before #510: a call may drive what its task only reads, or
        # nothing, which hides crossings. No node stands for an argument, so any
        # subroutine beside any test counts. Only a re-parse mends that.
        return full_rebuild("database predates task arguments bound per `ifdef branch")

    if "elements" in _later_readings(meta.get(CDC_READING_META)) and any(
        multi_bit(type_text) or many_elements(dims) for type_text, dims in store.load_read_types()
    ):
        # Built before #548: no unit says that a process reads one element only,
        # so its crossing counts as wide. Before #509 one of an array of single
        # bits counted as one bit, which hid it. Only a re-parse mends both.
        return full_rebuild("database predates the elements a process reads")

    if progress is not None:
        progress("scanning for changed files")
    discovered = _discover(root, base, options, inputs, max_kb)
    current = _current_hashes(base, inputs, discovered)
    changes = diff_hashes(stored_hashes, current)
    stale = _changed_includes(store, base, options, inputs, discovered, current, changes)
    discovered, include_order = _include_order(discovered, base, options, inputs)
    # A `[cdc] static` change (#237) is applied like an SDC edit: it changes
    # no node or edge, only the whole-design summaries. With file changes the
    # incremental path below recomputes them with the new list; without, they
    # are recomputed here from the database (the SQL-native scans).
    # The `[cdc] same_clock` groups (#248) and `async_groups` mode (#276)
    # likewise; a database without the mode key was built with the default.
    cdc_changed = (
        meta.get("cdc_static", "[]") != static_meta(options)
        or meta.get("cdc_same_clock", "[]") != same_clock_meta(options)
        or meta.get("cdc_async_groups", json.dumps(DEFAULT_ASYNC_GROUPS))
        != async_groups_meta(options)
        or meta.get("cdc_reset_reads", json.dumps(DEFAULT_RESET_READS)) != reset_reads_meta(options)
        or meta.get("cdc_quasi_static", "[]") != quasi_static_meta(options)
        or meta.get("cdc_clock_cells", "[]") != clock_cells_meta(options)
        or meta.get("rdc_implies", "[]") != implies_meta(options)
    )
    outdated = _outdated_reading(store, meta.get(CDC_READING_META))
    # Units stored without the macro state they read (#483): whether they are
    # current is unknown, so they are parsed again, with or without a change.
    unknown = {path: "macro state not recorded" for path in store.load_units_without_macro_deps()}
    # Likewise those that fell back before #484, without the other texts' headers.
    for path in store.load_units_without_fallback_includes(fallback.NOTE):
        unknown.setdefault(path, "fallback includes not recorded")
    # And the modules an `update` before #497 may have confused.
    if HEADER_SCOPE_META not in meta:
        for path in store.load_units_sharing_declarations():
            unknown.setdefault(path, "shared header's module not recorded")
    # And the undeclared nets one before #496 rated as declared.
    if meta.get(UNDECLARED_NETS_META) != UNDECLARED_NETS:
        for path in store.load_units_overrating_undeclared_nets():
            unknown.setdefault(path, "confidence of an undeclared net too high")
        for path in store.load_units_with_undeclared_orphans():
            unknown.setdefault(path, "module of an undeclared net not recorded")
    # And those with an include from before #543: what it read is not known.
    for path in store.load_units_without_include_records():
        unknown.setdefault(path, "included files not recorded")
    # And those that may hold a register stored as combinational before #519.
    if VHDL_REGISTERS_META not in meta:
        for path in store.load_units_with_vhdl_assignments():
            unknown.setdefault(path, "clock of a concurrent assignment not recorded")
    # And those with an expression on a port, not followed before #520.
    if PORT_EXPRESSIONS_META not in meta:
        for path in store.load_units_with_port_expressions():
            unknown.setdefault(path, "expression on a port not recorded")
    for path, why in stale.items():
        unknown.setdefault(path, why)
    # And the SDC files from before #521 and #582: no object says -hierarchical.
    if "top-level-names" in _later_readings(meta.get(CDC_READING_META)):
        for path in store.load_units_with_sdc_objects():
            if _MAYBE_HIERARCHICAL_RE.search(_text_of(base / path)):
                unknown.setdefault(path, "-hierarchical not recorded")
    # And those from before #531 with a name that kept its braces.
    if "clock-names" in _later_readings(meta.get(CDC_READING_META)):
        for path in store.load_units_with_clock_names():
            if _QUOTED_NAME_RE.search(_text_of(base / path)):
                unknown.setdefault(path, "clock and power domain names not unquoted")
    # And those from before #532 with a clock that may have an object without a
    # query.
    if "clock-objects" in _later_readings(meta.get(CDC_READING_META)):
        for path in store.load_units_with_virtual_clocks():
            unknown.setdefault(path, "clock objects without a query not recorded")
    # And those from before #533 with a -source on the clock pin of a register,
    # which was bound to no net.
    if "source-pins" in _later_readings(meta.get(CDC_READING_META)):
        for path, pattern in store.load_clock_sources():
            if register_pin(pattern) in REGISTER_SOURCE_PINS:
                unknown.setdefault(path, "-source clock pins not bound")
    # And those from before #530 with a flattened name that keeps the brackets.
    if "flat-indexes" in _later_readings(meta.get(CDC_READING_META)):
        for path in store.load_units_with_sdc_objects():
            if _FLAT_INDEX_RE.search(_text_of(base / path)):
                unknown.setdefault(path, "flattened names with an index not read")
    # And those from before #529 that may name an instance whose name holds a /.
    if "slash-names" in _later_readings(meta.get(CDC_READING_META)) and store.has_slash_names():
        for path in store.load_units_with_sdc_objects():
            if b"/" in _text_of(base / path):
                unknown.setdefault(path, "instance names with a / not read")
    # And those from before #647 with a path and -hierarchical, which a pin of a
    # black-box cell did not say.
    if "paths-from-top" in _later_readings(meta.get(CDC_READING_META)):
        for path in store.load_units_with_sdc_objects():
            if _HIERARCHICAL_PATH_RE.search(_text_of(base / path)):
                unknown.setdefault(path, "-hierarchical paths not recorded")
    reordered = _reordered(meta.get(FILELIST_ORDER_META), _filelist_order(discovered, inputs))
    if not changes and not cdc_changed and not outdated and not unknown and not reordered:
        report.up_to_date = True
        report.elapsed_s = time.perf_counter() - started
        return report
    if not changes and not unknown and not reordered:
        if check_only:
            return report
        if progress is not None:
            progress(
                "recomputing summaries "
                "([cdc] static, same_clock, async_groups or reset_reads changed)"
                if cdc_changed
                else f"recomputing summaries (database predates {outdated})"
            )
        # Every stored unit is reused as is.
        units = store.unit_count()
        report.build = BuildReport(
            root=root, db_path=db_path, parsed_files=units, reused_files=units
        )
        # Marked out of date until the last write below, so no interruption
        # leaves the settings and the summaries of two runs side by side.
        store.begin_summary_refresh()
        store.set_meta("cdc_static", static_meta(options))
        store.set_meta("cdc_same_clock", same_clock_meta(options))
        store.set_meta("cdc_async_groups", async_groups_meta(options))
        store.set_meta("cdc_reset_reads", reset_reads_meta(options))
        store.set_meta("cdc_quasi_static", quasi_static_meta(options))
        store.set_meta("cdc_clock_cells", clock_cells_meta(options))
        store.set_meta("rdc_implies", implies_meta(options))
        store.set_meta(CDC_READING_META, CDC_READING)
        _refresh_summaries_and_counts_from_db(store, report.build, options)
        report.build.warnings = [
            *options.warnings,
            *unmatched_warnings(store),
            *header_copy_warnings(store),
            *unclear_clock_warnings(store),
            *macro_clock_warnings(store),
        ]
        report.elapsed_s = time.perf_counter() - started
        return report
    stored_order = meta.get(INCLUDE_ORDER_META)
    if stored_order is None and include_order:
        # Built before #443 in plain sorted order: its stored units were
        # preprocessed in another order than a build now uses.
        return full_rebuild("database predates the include-aware discovery order")
    prior_order = set(json.loads(stored_order)) if stored_order else set()
    dependencies = store.load_dependency_graph()
    seeds = {path: "changed" for path in changes.changed}
    seeds.update({path: "removed" for path in changes.removed})
    # A file that moves after its includers, or back, changes where its
    # macros enter the shared table (#443): re-parse it and its dependents.
    for path in sorted(prior_order ^ set(include_order)):
        seeds.setdefault(path, "include order changed")
    # The include may stand in a header: what includes that is dirty too (#484).
    seeds.update(newly_resolvable_includes(dependencies, changes.added))
    dirty = dirty_closure(dependencies, seeds)
    dirty.update({path: "added" for path in changes.added})
    for path, why in unknown.items():
        dirty.setdefault(path, why)
    discovered_relpaths = {found.relpath for found in discovered}
    # The link makes the node and the edges of a filelist from its present text
    # on every run, but writes only those of the files named here (#581).
    filelists = (set(changes.changed) | set(changes.added)) - discovered_relpaths
    filelists &= current.keys()

    def attempt() -> UpdateReport:
        report.reparsed = {path: why for path, why in dirty.items() if path in discovered_relpaths}
        report.removed = changes.removed
        # Files reparsed this run (dirty closure ∩ discovered) plus removed ones —
        # the set whose pass-2 refs the incremental linker re-resolves.
        dirty_files = set(report.reparsed) | set(report.removed) | filelists

        prior_file_warnings = store.load_file_warnings()
        prior_file_errors = store.load_file_errors()
        # The database exists and its schema/root/options matched above, so the delta
        # write applies; save_incremental still self-checks: if the database changed
        # underneath us it rewrites it whole, or refuses the bounded path's partial
        # graph (PartialGraphError, #494) and the update rebuilds.

        # Selective IR decode (#119): on the bounded path (the default, SV-only, no
        # enrich) clean units are macro-replayed from the small `macro_events` column
        # and only the dirty/affected units' full IRs are decoded — the prior build's
        # entire IR set never needs to be resident. Bind/config directives still need a
        # full re-link, so the path raises and we retry with the legacy full decode.
        has_vhdl = any(f.language is Language.VHDL for f in discovered)
        # Another compile order needs it too (#581).
        if options.bounded_link and not options.enrich and not has_vhdl and not reordered:
            if not store.in_wal_mode():
                # The delta could not be written (#494). An earlier version stored
                # it as the whole design here, which this rebuild also repairs.
                return full_rebuild(NOT_WAL_REASON)
            macro_all = store.load_macro_events()
            if not macro_all:
                return full_rebuild("no stored parse results")
            macro_lite = {p: ev for p, ev in macro_all.items() if p not in dirty}
            try:
                report.build = _execute(
                    root,
                    db_path,
                    options,
                    inputs=inputs,
                    reuse={},
                    discovered=discovered,
                    prior_warnings=prior_file_warnings,
                    progress=progress,
                    tick=tick,
                    incremental=True,
                    dirty_files=dirty_files,
                    macro_lite=macro_lite,
                    prior_errors=prior_file_errors,
                    include_order=include_order,
                    check_only=check_only,
                )
                report.reparsed.update(report.build.late_reparsed)
                report.elapsed_s = time.perf_counter() - started
                return report
            except _SelectiveLinkUnavailable:
                pass  # fall through to the full-decode path below

        stored_units = store.load_units()
        if not stored_units:
            return full_rebuild("no stored parse results")
        reuse = {path: unit for path, unit in stored_units.items() if path not in dirty}
        report.build = _execute(
            root,
            db_path,
            options,
            inputs=inputs,
            reuse=reuse,
            discovered=discovered,
            prior_warnings=prior_file_warnings,
            progress=progress,
            tick=tick,
            incremental=True,
            dirty_files=dirty_files,
            include_order=include_order,
            reordered=reordered,
            check_only=check_only,
        )
        report.reparsed.update(report.build.late_reparsed)
        report.elapsed_s = time.perf_counter() - started
        return report

    # #284, #629: a clean unit whose clocked process inlines a package task, or
    # which has an instance of a primitive, that changed is re-parsed too (with its
    # include dependents), then the update runs again; if that adds nothing to
    # re-parse, rebuild instead.
    while True:
        try:
            return attempt()
        except _CalleesChanged as exc:
            grown = {
                path: why
                for path, why in dirty_closure(dependencies, exc.files).items()
                if path not in dirty
            }
            if not set(grown) & discovered_relpaths:
                return full_rebuild("a package task or primitive changed under a clean caller")
            dirty.update(grown)
        except _HeaderUnitsChanged as exc:
            dirty.update(exc.files)
        except (PartialGraphError, DanglingEdgeError) as exc:
            return full_rebuild(str(exc))
        except _CheckedOnly as exc:
            # Headers that are no source files too, but not what is gone.
            gone = set(changes.removed) - discovered_relpaths
            report.reparsed = {path: why for path, why in dirty.items() if path not in gone}
            report.reparsed.update(exc.report.late_reparsed)
            return report


def scan_changes(root: Path, db_path: Path, options: BuildOptions | None = None) -> ChangeSet:
    """Hash-diff the working tree against the stored build (``detect-changes``).

    Raises :class:`SchemaVersionError` for an incompatible database.
    """
    options = options if options is not None else BuildOptions()
    root = root.resolve()
    base = root.parent if root.is_file() else root
    max_kb = (
        options.max_file_size_kb
        if options.max_file_size_kb is not None
        else DEFAULT_MAX_FILE_SIZE_KB
    )
    store = SqliteStore(db_path)
    stored_hashes = store.load_file_hashes()
    inputs = _resolve_inputs(options, base)
    discovered = _discover(root, base, options, inputs, max_kb)
    current = _current_hashes(base, inputs, discovered)
    changes = diff_hashes(stored_hashes, current)
    _changed_includes(store, base, options, inputs, discovered, current, changes)
    return changes


def included_names(db_path: Path) -> frozenset[str]:
    """The file names (without directory) that the sources of a stored build
    include, found or not (#543); none without a readable database."""
    try:
        records = SqliteStore(db_path).load_include_records()
    except (OSError, sqlite3.Error, SchemaVersionError):
        return frozenset()
    return frozenset(
        PurePosixPath(name).name
        for includes, _ in records.values()
        for names in includes.values()
        for name in names
    )


def _changed_includes(
    store: SqliteStore,
    base: Path,
    options: BuildOptions,
    inputs: _Inputs,
    discovered: list[DiscoveredFile],
    current: Mapping[str, str],
    changes: ChangeSet,
) -> dict[str, str]:
    """The stored units an include of which reads something else now, with the
    reason (#543). The headers go into *changes*.

    A header need not be a source file: it may have another suffix
    (``body.inc``), or a filelist does not name it, or a skip guard applies to
    it. *current* has no hash of it then. Every include is looked up again, by
    the search a build does, so a header that appears, goes, or now stands
    before another one in the search counts too."""
    finder = Preprocessor(
        base=base,
        incdirs=inputs.incdirs,
        auto_incdirs=source_dirs(discovered, base) if options.auto_incdirs else [],
    )

    @functools.cache
    def now(header: str) -> str | None:
        """The hash of *header*; None if there is no such file."""
        path = base / header
        if not path.is_file():
            return None
        try:
            return current.get(header) or header_hash(path.read_bytes())
        except OSError:
            return header_hash(None)

    find = functools.cache(finder.find_include)  # the same for every file of a directory
    stale: dict[str, str] = {}
    changed, added, removed = set(changes.changed), set(changes.added), set(changes.removed)
    records = store.load_include_records()
    read = {header for _, headers in records.values() for header in headers}
    for path, (includes, headers) in records.items():
        for header, before in headers.items():
            if now(header) not in (None, before):
                stale.setdefault(path, f"includes {header}")
                changed.add(header)
        for includer, names in includes.items():
            directory = posixpath.dirname(includer)
            for name, target in names.items():
                found = find(name, directory)
                if found == target:
                    continue
                if target is None:
                    why = f"include {name!r} now resolvable"
                elif found is None:
                    why = f"include {name!r} no longer resolvable"
                else:
                    why = f"include {name!r} now reads {found}"
                stale.setdefault(path, why)
                if target is not None and now(target) is None:
                    removed.add(target)
                if found is not None and found not in read and found not in current:
                    added.add(found)
    # A filelist can name a header that is gone: it is removed, not changed too.
    changes.changed = sorted(changed - removed)
    changes.added = sorted(added)
    changes.removed = sorted(removed)
    return stale


def _current_hashes(
    base: Path, inputs: _Inputs, discovered: list[DiscoveredFile]
) -> dict[str, str]:
    """Content hashes of the present tree: sources plus filelists."""
    current = {found.relpath: found.content_hash for found in discovered}
    seen: set[Path] = set()
    for fl in inputs.filelists:
        for filelist_meta in _filelist_meta(fl, base, seen):
            current.setdefault(filelist_meta.path, filelist_meta.content_hash)
    return current


def _library_for(path: Path, libraries: dict[str, Path]) -> str:
    """The VHDL library *path* compiles into: longest matching mapped prefix."""
    best = DEFAULT_LIBRARY
    best_len = -1
    for name, lib_path in libraries.items():
        lib_path = lib_path.resolve()
        if path == lib_path or lib_path in path.parents:
            depth = len(lib_path.parts)
            if depth > best_len:
                best, best_len = name, depth
    return best


#: The unit of the LIBRARY nodes, which belong to no file.
_VHDL_LIBRARIES = "<vhdl-libraries>"


def _library_ir(file_libs: dict[str, str], libraries: dict[str, Path]) -> FileIR:
    """LIBRARY nodes + LIBRARY->FILE DECLARES edges for the VHDL files seen.

    Emitted as an adapter IR (the FILELIST pattern); parser-emitted FILE
    nodes win the linker's first-occurrence dedupe, so the minimal FILE
    stubs here only matter if a file somehow failed to parse.
    """
    ir = FileIR(path=_VHDL_LIBRARIES)
    seen: set[str] = set()
    for relpath, library in file_libs.items():
        lib_id = library_node_id(library)
        if library not in seen:
            seen.add(library)
            attrs: dict[str, object] = {}
            mapped = libraries.get(library)
            if mapped is not None:
                attrs["path"] = str(mapped)
            ir.nodes.append(
                Node(
                    id=lib_id,
                    kind=NodeKind.LIBRARY,
                    name=library,
                    qualified_name=library,
                    language=Language.VHDL,
                    attrs=attrs,
                )
            )
        ir.nodes.append(
            Node(
                id=file_node_id(relpath),
                kind=NodeKind.FILE,
                name=Path(relpath).name,
                qualified_name=relpath,
                file=relpath,
                language=Language.VHDL,
            )
        )
        ir.local_edges.append(Edge(src=lib_id, dst=file_node_id(relpath), kind=EdgeKind.DECLARES))
    return ir


def _walk_filelists(fl: Filelist, seen: set[Path]) -> list[Filelist]:
    if fl.path in seen:
        return []
    seen.add(fl.path)
    result = [fl]
    for nested in fl.nested:
        result.extend(_walk_filelists(nested, seen))
    return result


def _filelist_meta(fl: Filelist, base: Path, seen: set[Path]) -> list[FileMeta]:
    """files-table records for filelists (feeds the M4 incremental rebuild)."""
    metas: list[FileMeta] = []
    for each in _walk_filelists(fl, seen):
        relpath = Path(os.path.relpath(each.path, base)).as_posix()
        try:
            data = each.path.read_bytes()
        except OSError:
            continue
        metas.append(
            FileMeta(
                path=relpath,
                language=Language.UNKNOWN,
                content_hash=hashlib.sha256(data).hexdigest(),
                size_bytes=len(data),
            )
        )
    return metas
