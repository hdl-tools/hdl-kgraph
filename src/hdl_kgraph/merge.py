"""Database merge: IP-block assembly (``hdl-kgraph merge``).

Assemble several independently-built block databases into one SoC-level
knowledge graph. Each block is built separately (often by a different team or
on a different machine), then merged here.

The merge point is the pass-2 linker, which is a pure function of the per-file
IRs persisted in ``file_irs``. Cross-file resolution is by *name*, not path, so
a module defined in block A resolves to an instance in block B for free once
both IRs are in one list. Therefore:

    merge = union the per-file IRs across the source DBs, run ``link_graph``
    once, save.

The result is byte-identical to a monolithic build of the same files under the
same ``--root`` (Mode A — all sources must share the build root). FILELIST and
VHDL ``library`` adapter nodes are not in ``file_irs`` (they are generated fresh
at build time); they are recovered directly from each source graph and unioned
back in as synthetic adapter IRs, so VHDL-library and filelist designs merge
faithfully too. See ``docs/usage/merge-design.md``.

The ``[build] top``, ``[cdc] static``, ``[cdc] same_clock`` and ``[cdc]
async_groups`` (#276) settings each source was built with (its ``top`` /
``cdc_static`` / ``cdc_same_clock`` / ``cdc_async_groups`` meta) are combined,
fed to the link (the tops decide the SDC guards of the ``create_clock``
evidence, #331, and the DUT of each cocotb testbench, #341/#353) and the summaries
and written to the merged meta, so the merged CDC/RDC view keeps them (#263):
see :func:`combine_cdc_settings`.

Out of scope: enrichment (whole-design; enriched sources are refused) and
``update`` on a merged database (it falls back to a full rebuild).
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path
from typing import Any

from hdl_kgraph.config import (
    ASYNC_GROUPS_MODES,
    DEFAULT_ASYNC_GROUPS,
    DEFAULT_RESET_READS,
    RESET_READS_MODES,
)
from hdl_kgraph.graph import primitives
from hdl_kgraph.graph.builder import link_graph
from hdl_kgraph.graph.clocks import same_clock_groups
from hdl_kgraph.graph.summary import build_summaries
from hdl_kgraph.parser.base import FileIR
from hdl_kgraph.parser.python import cocotb_duts, retarget_duts
from hdl_kgraph.pipeline import (
    NET_SCOPES_META,
    header_copy_warnings,
    unclear_clock_warnings,
    unmatched_warnings,
)
from hdl_kgraph.schema import Edge, Node, NodeKind
from hdl_kgraph.storage import ir_codec
from hdl_kgraph.storage.ir_codec import IR_CODEC_VERSION
from hdl_kgraph.storage.sqlite_store import (
    FileMeta,
    SchemaVersionError,
    SqliteStore,
    StoredUnit,
)

ProgressFn = Callable[[str], None]

#: Prefix stamped into a merged database's ``options_hash`` so a later
#: ``update`` recognizes it and falls back to a full rebuild.
MERGED_SENTINEL_PREFIX = "merged:"

#: Adapter (FILELIST / LIBRARY) node kinds recovered from the source graph and
#: re-emitted as synthetic IRs (they are never persisted in ``file_irs``).
_ADAPTER_KINDS = (NodeKind.FILELIST, NodeKind.LIBRARY)


class OnConflict(str, Enum):
    """Policy for two sources holding the same path with different content."""

    ERROR = "error"  # default: refuse, naming the file
    FIRST = "first"  # keep the earlier source's version
    LAST = "last"  # keep the later source's version


class MergeError(Exception):
    """A merge could not proceed (gating failure or an unresolved conflict)."""


@dataclass
class CdcSettings:
    """The summary settings a database records besides its graph (#263): the
    ``[build] top`` modules, the ``[cdc] static`` patterns and the canonical
    ``[cdc] same_clock`` groups (``clocks.same_clock_groups``)."""

    top: list[str] = field(default_factory=list)
    static: list[str] = field(default_factory=list)
    same_clock: list[list[str]] = field(default_factory=list)
    #: The ``[cdc] async_groups`` mode (#276).
    async_groups: str = DEFAULT_ASYNC_GROUPS
    #: The ``[cdc] reset_reads`` mode (#820).
    reset_reads: str = DEFAULT_RESET_READS
    #: The ``[cdc] quasi_static`` patterns (#827).
    quasi_static: list[str] = field(default_factory=list)
    #: The ``[cdc] clock_cells`` entries (#819), as ``(cell, clock_in, clock_out)``.
    clock_cells: list[tuple[str, str, str]] = field(default_factory=list)
    #: The ``[rdc] implies`` pairs (#823), as ``(reset, implied reset)``.
    implies: list[tuple[str, str]] = field(default_factory=list)


def _meta_json(meta: dict[str, str], key: str, src: Path, warnings: list[str]) -> list:
    """The JSON list stored under meta *key* (``[]`` when absent: a database
    built before the key existed, or without the setting)."""
    raw = meta.get(key)
    if raw is None:
        return []
    try:
        value = json.loads(raw)
    except ValueError:
        value = None
    if not isinstance(value, list):
        warnings.append(f"{src}: unreadable {key!r} meta {raw!r}; ignored")
        return []
    return value


def source_cdc_settings(meta: dict[str, str], src: Path, warnings: list[str]) -> CdcSettings:
    """The :class:`CdcSettings` a source database was built with, from its
    ``top``, ``cdc_static``, ``cdc_same_clock`` and ``cdc_async_groups`` meta
    (what ``build`` writes).
    A malformed value is ignored with a warning appended to *warnings*."""
    top = [t for t in _meta_json(meta, "top", src, warnings) if isinstance(t, str)]
    static = [s for s in _meta_json(meta, "cdc_static", src, warnings) if isinstance(s, str)]
    groups = [
        [m for m in group if isinstance(m, str)]
        for group in _meta_json(meta, "cdc_same_clock", src, warnings)
        if isinstance(group, list)
    ]
    async_groups = DEFAULT_ASYNC_GROUPS
    raw = meta.get("cdc_async_groups")
    if raw is not None:
        try:
            value = json.loads(raw)
        except ValueError:
            value = None
        if value in ASYNC_GROUPS_MODES:
            async_groups = str(value)
        else:
            warnings.append(f"{src}: unreadable 'cdc_async_groups' meta {raw!r}; ignored")
    reset_reads = DEFAULT_RESET_READS
    raw = meta.get("cdc_reset_reads")
    if raw is not None:
        try:
            value = json.loads(raw)
        except ValueError:
            value = None
        if value in RESET_READS_MODES:
            reset_reads = str(value)
        else:
            warnings.append(f"{src}: unreadable 'cdc_reset_reads' meta {raw!r}; ignored")
    quasi = [s for s in _meta_json(meta, "cdc_quasi_static", src, warnings) if isinstance(s, str)]
    return CdcSettings(
        top=top,
        static=static,
        same_clock=same_clock_groups(groups),
        async_groups=async_groups,
        reset_reads=reset_reads,
        quasi_static=quasi,
        clock_cells=sorted(
            {
                (str(e[0]), str(e[1]), str(e[2]))
                for e in _meta_json(meta, "cdc_clock_cells", src, warnings)
                if isinstance(e, list) and len(e) == 3 and all(isinstance(x, str) for x in e)
            }
        ),
        implies=sorted(
            {
                (str(e[0]), str(e[1]))
                for e in _meta_json(meta, "rdc_implies", src, warnings)
                if isinstance(e, list) and len(e) == 2 and all(isinstance(x, str) for x in e)
            }
        ),
    )


def _settings_kwargs(settings: CdcSettings) -> dict[str, Any]:
    """The ``quasi_static`` (#827), ``clock_cells`` (#819) and ``implies``
    (#823) keyword arguments of ``build_summaries``, each only when set, so the
    call reads as before."""
    kwargs: dict[str, Any] = {}
    if settings.quasi_static:
        kwargs["quasi_static"] = settings.quasi_static
    if settings.clock_cells:
        kwargs["clock_cells"] = settings.clock_cells
    if settings.implies:
        kwargs["implies"] = settings.implies
    return kwargs


def combine_cdc_settings(
    per_source: list[tuple[Path, CdcSettings]], warnings: list[str]
) -> CdcSettings:
    """Combine the sources' :class:`CdcSettings` for the merged database (#263).

    ``static`` is the union of the patterns (a tie in any block holds in the
    assembled design) and ``same_clock`` the canonical union of the groups
    (groups sharing a member are one domain, as within one config). ``top``
    is the union too, but a top is a whole-design choice: when the sources
    name different tops, the union may list a block's top as a design top,
    so a warning appended to *warnings* says so (``merge --config`` sets it).
    ``async_groups`` (#276) is the sources' mode when they agree, else the
    default (``"synchronized"``, which hides less), with a warning, and so
    is ``reset_reads`` (#820; the default ``"cdc"`` hides less). ``quasi_static``
    (#827), ``clock_cells`` (#819) and ``implies`` (#823) are unions.
    """
    tops = {tuple(sorted(set(s.top))) for _, s in per_source}
    modes = sorted({s.async_groups for _, s in per_source})
    reset_modes = sorted({s.reset_reads for _, s in per_source})
    combined = CdcSettings(
        top=sorted({t for _, s in per_source for t in s.top}),
        static=sorted({p for _, s in per_source for p in s.static}),
        same_clock=same_clock_groups(g for _, s in per_source for g in s.same_clock),
        async_groups=modes[0] if len(modes) == 1 else DEFAULT_ASYNC_GROUPS,
        reset_reads=reset_modes[0] if len(reset_modes) == 1 else DEFAULT_RESET_READS,
        quasi_static=sorted({p for _, s in per_source for p in s.quasi_static}),
        clock_cells=sorted({c for _, s in per_source for c in s.clock_cells}),
        implies=sorted({p for _, s in per_source for p in s.implies}),
    )
    if len(reset_modes) > 1:
        named = "; ".join(f"{src}: {s.reset_reads!r}" for src, s in per_source)
        warnings.append(
            f"sources were built with different [cdc] reset_reads ({named}); the "
            f"merged summaries use {combined.reset_reads!r}. Pass `merge --config` to set it."
        )
    if len(modes) > 1:
        named = "; ".join(f"{src}: {s.async_groups!r}" for src, s in per_source)
        warnings.append(
            f"sources were built with different [cdc] async_groups ({named}); the "
            f"merged summaries use {combined.async_groups!r}. Pass `merge --config` to set it."
        )
    if len(tops) > 1:
        named = "; ".join(f"{src}: {sorted(set(s.top))}" for src, s in per_source)
        warnings.append(
            f"sources were built with different [build] top ({named}); the merged "
            f"summaries use their union {combined.top}. Pass `merge --config` to set it."
        )
    return combined


@dataclass
class MergeReport:
    """Outcome of a :func:`run_merge` call."""

    db_path: Path
    root: Path
    sources: list[Path]
    units_merged: int = 0
    conflicts_resolved: list[str] = field(default_factory=list)
    node_count: int = 0
    edge_count: int = 0
    unresolved_count: int = 0
    warnings: list[str] = field(default_factory=list)
    # Wall-clock of the single pass-2 link over the unioned IRs, and of the
    # whole merge. The link is "paid once" no matter how many blocks merge —
    # the value subtree caching trades a re-parse for (see docs/scale/benchmarks.md).
    link_s: float = 0.0
    elapsed_s: float = 0.0


@dataclass
class _Kept:
    """A merged compilation unit and the bookkeeping for conflict reporting."""

    ir: FileIR
    unit: StoredUnit
    meta: FileMeta
    source: Path
    #: Whether the source was built with ``[build] top`` (its ``top`` meta is
    #: a non-empty list): its cocotb DUTs are those tops, not the filename's.
    built_with_tops: bool = False


def _node_from_graph(graph: object, node_id: str) -> Node:
    """Reconstruct a :class:`Node` from a persisted graph node, verbatim."""
    data = graph.nodes[node_id]  # type: ignore[attr-defined]
    return Node(
        id=node_id,
        kind=data["kind"],
        name=data["name"],
        qualified_name=data["qualified_name"],
        file=data["file"],
        line_span=tuple(data["line_span"]),
        language=data["language"],
        attrs=dict(data["attrs"]),
    )


def _gate_source(db_path: Path) -> tuple[SqliteStore, dict[str, str]]:
    """Open *db_path* read-only and refuse anything merge can't safely union.

    Returns the store and its meta. Raises :class:`MergeError` for a schema /
    codec / enrichment problem so the CLI surfaces a clean message instead of a
    silent fallback.
    """
    store = SqliteStore(db_path)
    # Bring an older but in-place-upgradable schema forward, mirroring update;
    # an un-migratable database still raises SchemaVersionError on load below.
    store.migrate()
    try:
        meta = store.load_meta()
    except SchemaVersionError as exc:
        raise MergeError(str(exc)) from exc
    if meta.get("ir_codec_version") != IR_CODEC_VERSION:
        raise MergeError(
            f"{db_path} has IR codec version {meta.get('ir_codec_version')!r}; this "
            f"hdl-kgraph expects {IR_CODEC_VERSION!r}. Re-run `hdl-kgraph build` on the source."
        )
    if store.load_discrepancies():
        raise MergeError(
            f"{db_path} is an enriched build; merge operates on the syntactic graph only. "
            "Build the source without --enrich, then enrich the merged design as a "
            "whole-design step."
        )
    return store, meta


def _node_fingerprint(node: Node) -> str:
    """A stable identity for an adapter node, to detect cross-source divergence."""
    return json.dumps(
        [
            node.kind.value,
            node.name,
            node.qualified_name,
            node.file,
            list(node.line_span),
            node.language.value,
            node.attrs,
        ],
        sort_keys=True,
        default=list,
    )


class _AdapterUnion:
    """Accumulates FILELIST / LIBRARY adapter material across the source graphs.

    These nodes are not in ``file_irs`` — they are generated fresh at build time
    — so the only faithful source is each persisted graph. A node id appearing
    in two sources must be identical; divergence is a real conflict (the same
    relpath under a shared root cannot describe two different filelists).
    """

    def __init__(self) -> None:
        self.nodes: dict[str, Node] = {}
        self.edges: dict[tuple[str, str, object], Edge] = {}
        self.target_files: dict[str, Node] = {}  # FILE endpoints, kept as stubs

    def absorb(self, graph: object, source: Path) -> None:
        adapter_ids = {
            nid
            for nid, data in graph.nodes(data=True)  # type: ignore[attr-defined]
            if data["kind"] in _ADAPTER_KINDS
        }
        for nid in adapter_ids:
            node = _node_from_graph(graph, nid)
            existing = self.nodes.get(nid)
            if existing is None:
                self.nodes[nid] = node
            elif _node_fingerprint(existing) != _node_fingerprint(node):
                raise MergeError(
                    f"conflicting {node.kind.value} node {nid!r} across sources "
                    f"(differs in {source}); merge requires consistent inputs under a shared root."
                )
        for src in adapter_ids:
            for _, dst, data in graph.out_edges(src, data=True):  # type: ignore[attr-defined]
                key = (src, dst, data["kind"])
                if key not in self.edges:
                    self.edges[key] = Edge(
                        src=src,
                        dst=dst,
                        kind=data["kind"],
                        confidence=data["confidence"],
                        attrs=dict(data["attrs"]),
                    )
                if dst not in adapter_ids and dst not in self.target_files:
                    self.target_files[dst] = _node_from_graph(graph, dst)

    def to_ir(self, parser_node_ids: set[str]) -> FileIR:
        """One synthetic IR; FILE endpoints already provided by a parser IR are
        dropped so the parser's rich node wins the linker's first-occurrence dedup."""
        ir = FileIR(path="<merged-adapters>")
        ir.nodes.extend(self.nodes.values())
        ir.nodes.extend(
            node
            for nid, node in self.target_files.items()
            if nid not in self.nodes and nid not in parser_node_ids
        )
        ir.local_edges.extend(self.edges.values())
        return ir


def _resolve_conflict(
    kept: dict[str, _Kept],
    path: str,
    incoming: _Kept,
    on_conflict: OnConflict,
    report: MergeReport,
) -> None:
    """Insert or reconcile *incoming* for *path* under the conflict policy.

    Dedup is authoritative and happens before ``link_graph`` because the linker
    keeps the first occurrence of a node id and silently drops a later same-id
    node — so two divergent versions of one path must be reduced to one here.
    """
    existing = kept.get(path)
    if existing is None:
        kept[path] = incoming
        return
    if existing.meta.content_hash == incoming.meta.content_hash:
        return  # same file in two blocks — keep one, no conflict
    if on_conflict is OnConflict.ERROR:
        raise MergeError(
            f"conflicting content for {path!r}: {existing.source} and {incoming.source} hold "
            "different versions of the same file. Re-run with --on-conflict first|last to pick one."
        )
    if on_conflict is OnConflict.LAST:
        kept[path] = incoming
        report.conflicts_resolved.append(f"{path} (kept {incoming.source})")
    else:  # FIRST
        report.conflicts_resolved.append(f"{path} (kept {existing.source})")


def _retarget_cocotb(kept: dict[str, _Kept], tops: list[str]) -> None:
    """Expand each kept cocotb IR's refs over the DUTs a build with the
    merged *tops* parses it against (:func:`cocotb_duts`, through
    :func:`retarget_duts`), in the linked IR and in its stored ``file_irs``
    row, so both match that build: the merged tops (#341) or, with none,
    the testbench's filename DUT (#353). With no merged tops, a unit whose
    source was built without tops already has its filename DUT and is
    skipped. A unit whose refs already match keeps its stored JSON byte for
    byte."""
    for rec in kept.values():
        if not tops and not rec.built_with_tops:
            continue
        ir = retarget_duts(rec.ir, cocotb_duts(rec.ir.path, tops))
        if ir == rec.ir:
            continue
        rec.ir = ir
        rec.unit = replace(rec.unit, ir=ir_codec.ir_to_json(ir))


def _unscoped_warnings(kept: dict[str, _Kept], unscoped: list[Path]) -> list[str]:
    """One line per source of *unscoped* whose nets do not say in which generate
    block they are (#476), when the merged design has SDC constraints: a name
    without the block still reaches such a net."""
    if not unscoped or not any(
        node.kind in (NodeKind.CLOCK, NodeKind.TIMING_CONSTRAINT)
        for rec in kept.values()
        for node in rec.ir.nodes
    ):
        return []
    holding = {
        rec.source
        for rec in kept.values()
        if any(node.kind is NodeKind.SIGNAL for node in rec.ir.nodes)
    }
    return [
        f"{src} does not say in which generate block its nets are, so an SDC name without "
        "the block still names a net in one; re-run `hdl-kgraph build` on the source"
        for src in unscoped
        if src in holding
    ]


def run_merge(
    sources: list[Path],
    db_path: Path,
    on_conflict: OnConflict = OnConflict.ERROR,
    progress: ProgressFn | None = None,
    cdc: CdcSettings | None = None,
) -> MergeReport:
    """Merge per-block databases *sources* into one graph at *db_path*.

    *cdc* overrides the ``top`` / ``[cdc]`` settings combined from the sources
    (:func:`combine_cdc_settings`); ``None`` combines them."""
    if not sources:
        raise MergeError("merge needs at least one source database")

    started = time.perf_counter()

    def emit(line: str) -> None:
        if progress is not None:
            progress(line)

    report = MergeReport(db_path=db_path, root=db_path, sources=list(sources))
    kept: dict[str, _Kept] = {}
    extra_files: dict[str, FileMeta] = {}
    source_option_hashes: list[str] = []
    adapters = _AdapterUnion()
    merged_root: str | None = None
    warnings: list[str] = []
    per_source_cdc: list[tuple[Path, CdcSettings]] = []
    unscoped: list[Path] = []  # built before a net said in which block it is (#476)

    for src in sources:
        emit(f"opening {src}")
        store, meta = _gate_source(src)

        root = meta.get("root", "")
        if merged_root is None:
            merged_root = root
        elif root != merged_root:
            raise MergeError(
                f"build root mismatch: {sources[0]} built at {merged_root!r}, {src} at {root!r}. "
                "Merge requires all sources to share the same --root (Mode A)."
            )
        source_option_hashes.append(meta.get("options_hash", ""))
        if NET_SCOPES_META not in meta:
            unscoped.append(src)
        if cdc is None:
            per_source_cdc.append((src, source_cdc_settings(meta, src, warnings)))

        graph, files, _ = store.load()
        if any(str(nid).startswith("elab:") for nid in graph.nodes):
            raise MergeError(
                f"{src} contains elaborated (enriched) nodes; merge operates on the "
                "syntactic graph only."
            )
        units = store.load_units()
        meta_by_path = {m.path: m for m in files}
        # Its own list: a malformed `top` meta is warned about once, above.
        built_with_tops = bool(source_cdc_settings(meta, src, []).top)

        for path, unit in units.items():
            file_meta = meta_by_path.get(path)
            if file_meta is None:  # defensive: a unit with no files row
                continue
            incoming = _Kept(
                ir=ir_codec.ir_from_json(unit.ir),
                unit=unit,
                meta=file_meta,
                source=src,
                built_with_tops=built_with_tops,
            )
            _resolve_conflict(kept, path, incoming, on_conflict, report)

        # Non-unit file records (skipped files, filelist .f metadata) carry no
        # IR but belong in the merged files table; union them under the same
        # content-hash policy so the merged DB's status/queries stay faithful.
        for path, file_meta in meta_by_path.items():
            if path in units:
                continue
            prior = extra_files.get(path)
            if prior is None:
                extra_files[path] = file_meta
            elif prior.content_hash != file_meta.content_hash and on_conflict is OnConflict.ERROR:
                raise MergeError(
                    f"conflicting content for {path!r} across sources; re-run with "
                    "--on-conflict first|last."
                )
            elif on_conflict is OnConflict.LAST:
                extra_files[path] = file_meta

        # Recover FILELIST / LIBRARY adapter nodes from this source's graph.
        adapters.absorb(graph, src)

    if not kept:
        raise MergeError("no compilation units found in the source databases")

    warnings.extend(_unscoped_warnings(kept, unscoped))

    # The settings first: the link needs their tops (#331). Their warnings
    # still follow the linker's in the report.
    settings_warnings: list[str] = []
    if cdc is None:
        settings = combine_cdc_settings(per_source_cdc, settings_warnings)
    else:  # canonical like the combined settings, whatever the caller passed
        settings = CdcSettings(
            top=sorted(set(cdc.top)),
            static=sorted(set(cdc.static)),
            same_clock=same_clock_groups(cdc.same_clock),
            async_groups=cdc.async_groups,
            reset_reads=cdc.reset_reads,
            quasi_static=sorted(set(cdc.quasi_static)),
            clock_cells=sorted({(c[0], c[1], c[2]) for c in cdc.clock_cells}),
            implies=sorted({(p[0], p[1]) for p in cdc.implies}),
        )
    # A cocotb testbench's DUT was fixed at parse time from its source's tops;
    # re-target it to the merged ones (#341), or to its filename DUT when there
    # are none (#353), as a build with them parses it.
    _retarget_cocotb(kept, settings.top)

    # Combined IR list: parser IRs first, adapter IR last, so the parser's rich
    # FILE nodes win the linker's first-occurrence dedup over adapter stubs (the
    # same ordering contract as a monolithic build).
    parser_node_ids = {node.id for rec in kept.values() for node in rec.ir.nodes}
    combined_irs = [rec.ir for rec in kept.values()] + [adapters.to_ir(parser_node_ids)]
    # A primitive of one block may be instantiated in another (#629). The stored
    # IRs stay as parsed, as those of a build.
    udps = primitives.primitives_of(primitives.declared_in(combined_irs).values())
    combined_irs = [primitives.expand(ir, udps) for ir in combined_irs]
    warnings.extend(primitives.differing(udps))

    emit(f"linking {len(combined_irs)} unit(s) into the graph")
    _t_link = time.perf_counter()
    # The shared build root (consistent across sources, asserted above) lets the
    # linker canonicalize in-tree absolute file-refs onto the relpath keyspace (#164).
    # The configured tops decide the SDC guards of the create_clock evidence
    # (#295), as in `build` (#331).
    graph, ref_records = link_graph(
        combined_irs,
        warnings=warnings,
        root=Path(merged_root) if merged_root else None,
        tops=settings.top,
    )
    report.link_s = time.perf_counter() - _t_link
    warnings.extend(settings_warnings)
    summaries = {
        name: json.dumps(payload)
        for name, payload in build_summaries(
            graph,
            settings.top,
            settings.static,
            settings.same_clock,
            settings.async_groups,
            reset_reads=settings.reset_reads,
            **_settings_kwargs(settings),
        ).items()
    }

    # A path kept as a compilation unit owns its files-table row; drop any
    # non-unit record for the same path (parsed in one source, skipped in
    # another) so the files table never gets a duplicate primary key.
    files_out = [rec.meta for rec in kept.values()] + [
        meta for path, meta in extra_files.items() if path not in kept
    ]
    units_out = {path: rec.unit for path, rec in kept.items()}
    sentinel = (
        MERGED_SENTINEL_PREFIX
        + hashlib.sha256(",".join(sorted(source_option_hashes)).encode()).hexdigest()[:16]
    )
    root_path = Path(merged_root) if merged_root else db_path.parent

    emit(f"writing {db_path}")
    store = SqliteStore(db_path)
    store.save(
        graph,
        files_out,
        root=root_path,
        units=units_out,
        options_hash=sentinel,
        ref_records=ref_records,
        summaries=summaries,
    )
    # The settings the summaries used, in the meta keys `build` writes, so the
    # SQL fallback recomputes the same payload from this database (#263).
    store.set_meta("top", json.dumps(settings.top))
    store.set_meta("cdc_static", json.dumps(settings.static))
    store.set_meta("cdc_same_clock", json.dumps(settings.same_clock))
    store.set_meta("cdc_async_groups", json.dumps(settings.async_groups))
    store.set_meta("cdc_reset_reads", json.dumps(settings.reset_reads))
    store.set_meta("cdc_quasi_static", json.dumps(settings.quasi_static))
    store.set_meta("cdc_clock_cells", json.dumps([list(c) for c in settings.clock_cells]))
    store.set_meta("rdc_implies", json.dumps([list(p) for p in settings.implies]))
    # A tie or same-clock name that matches no net does nothing (#254).
    warnings.extend(unmatched_warnings(store))
    warnings.extend(header_copy_warnings(store))
    warnings.extend(unclear_clock_warnings(store))

    report.root = root_path
    report.units_merged = len(units_out)
    report.node_count = graph.number_of_nodes()
    report.edge_count = graph.number_of_edges()
    report.unresolved_count = sum(
        1 for _, data in graph.nodes(data=True) if data["attrs"].get("unresolved")
    )
    report.warnings = warnings
    report.elapsed_s = time.perf_counter() - started
    return report
