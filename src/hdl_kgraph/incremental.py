"""Change detection and dirty-set closure for incremental rebuilds (M4).

``update`` re-parses the files whose content hash changed plus their
preprocessor-dependent files, derived from the *stored* graph:

* reverse ``INCLUDES`` — editing (or removing) a header dirties every unit
  that spliced it;
* ``DEFINES_MACRO`` → reverse ``USES_MACRO`` — editing a file that defines a
  macro dirties every file that expanded it;
* unresolved ``INCLUDE_FILE`` stubs — an *added* file whose path now
  satisfies a previously failing ``\\`include`` dirties the includers.

Known limit (documented): the closure reads the stored graph, so an edit
that *newly* defines a macro some other unchanged file already uses by name
is not detected — ``update --full`` covers that case. Changed filelist
defines/incdirs change the build-options fingerprint instead and trigger a
full rebuild upstream.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import networkx as nx

from hdl_kgraph.config import CONFIG_FILENAME
from hdl_kgraph.graph.builder import DEFINITION_KINDS, RefRecord, ref_target_kinds
from hdl_kgraph.graph.header_copies import MODULE_KINDS
from hdl_kgraph.ids import file_node_id, stub_node_id
from hdl_kgraph.parser.base import FileIR
from hdl_kgraph.schema import EdgeKind, Language, NodeKind

_FILE_ID_PREFIX = "file:"

#: A resolution-target name key: (target node kind, name).
DefKey = tuple[NodeKind, str]


def definition_profiles(nodes: Iterable[tuple[str, Mapping[str, Any]]]) -> dict[DefKey, tuple]:
    """Map ``(kind, name)`` -> a hashable profile of its defining nodes.

    The profile captures every node field pass-2 resolution reads
    (``file``/``conditional``/``library``/``qualified_name``/``language``), so
    two builds whose resolution of a name would differ have different profiles
    for that name. Only :data:`DEFINITION_KINDS` participate — the kinds a
    global-name ref can resolve to.
    """
    buckets: dict[DefKey, list[tuple[str, ...]]] = defaultdict(list)
    for node_id, data in nodes:
        kind = data["kind"]
        if kind not in DEFINITION_KINDS:
            continue
        attrs = data.get("attrs") or {}
        buckets[(kind, str(data["name"]))].append(
            (
                node_id,
                str(data.get("file", "")),
                str(bool(attrs.get("conditional"))),
                str(attrs.get("library")),
                str(data.get("qualified_name", "")),
                getattr(data.get("language"), "value", str(data.get("language"))),
            )
        )
    return {key: tuple(sorted(rows)) for key, rows in buckets.items()}


def changed_definition_names(
    prior: Mapping[DefKey, tuple], new: Mapping[DefKey, tuple]
) -> set[DefKey]:
    """Definition names whose global profile changed between two builds."""
    return {key for key in prior.keys() | new.keys() if prior.get(key) != new.get(key)}


def changed_target_names(
    prior_graph: nx.MultiDiGraph, file_irs: list[FileIR], dirty_files: set[str]
) -> set[DefKey]:
    """``(kind, name)`` definitions touched by a dirty/removed file.

    A conservative superset of the names whose resolution can change: any
    definition declared in a reparsed/removed file or produced by such a unit
    (#446; prior side from the stored graph, new side from the fresh IRs).
    This intentionally over-includes (it
    flags a module whose *children* changed, e.g. a port added, even though its
    own node is unchanged) so a clean unit connecting to it re-resolves; the
    precise profile diff is a later refinement (#64-D).
    """
    changed: set[DefKey] = set()
    for _, data in prior_graph.nodes(data=True):
        if data["kind"] in DEFINITION_KINDS and (
            data.get("file", "") in dirty_files or data.get("unit", "") in dirty_files
        ):
            changed.add((data["kind"], data["name"]))
    for ir in file_irs:
        # #446: everything a dirty unit's IR holds, a header's spliced
        # definitions included (their `file` is the header).
        dirty_unit = ir.path in dirty_files
        for node in ir.nodes:
            if node.kind in DEFINITION_KINDS and (dirty_unit or node.file in dirty_files):
                changed.add((node.kind, node.name))
    return changed


def stub_modules_instantiated(
    ref_records: Iterable[RefRecord],
    file_irs: Iterable[FileIR],
    dirty_files: set[str],
    has_node: Callable[[str], bool],
) -> set[DefKey]:
    """``(MODULE, name)`` of each module with no body a dirty unit instantiates,
    before or now (#836): a stub whose node *has_node* in the prior build.

    A stub module's ports are made in the order the refs name them, and a
    positional connection binds by that order, so when a dirty unit's named
    connections change it, an instance of it in a clean unit can bind another
    port: every clean ref to it re-resolves, as one to a changed definition."""
    names = {
        r.target_name
        for r in ref_records
        if r.file in dirty_files and r.edge_kind is EdgeKind.INSTANTIATES
    }
    for ir in file_irs:
        if ir.path in dirty_files:
            names.update(
                ref.target_name
                for ref in ir.unresolved_refs
                if ref.edge_kind is EdgeKind.INSTANTIATES
            )
    return {
        (NodeKind.MODULE, name) for name in names if has_node(stub_node_id(NodeKind.MODULE, name))
    }


def shared_ref_srcs(
    ref_records: Iterable[RefRecord], file_irs: Iterable[FileIR], dirty_files: set[str]
) -> set[str]:
    """Ref srcs both a dirty and a clean unit hold a ref of (#446).

    A header spliced into several units copies its refs into each, and the
    full link keeps the edges of all of them. When a dirty unit's copy
    changes (it re-parses, or no longer splices the header) only re-resolving
    every copy gives the full link's edges. *ref_records* is the stored ref
    index; the dirty side also counts the fresh IRs'."""
    clean: set[str] = set()
    dirty: set[str] = set()
    for rec in ref_records:
        (dirty if rec.file in dirty_files else clean).add(rec.src_id)
    for ir in file_irs:
        if ir.path in dirty_files:
            dirty.update(ref.src_id for ref in ir.unresolved_refs)
    return clean & dirty


def _shares_nets(kind: str, attrs: Mapping[str, Any]) -> bool:
    """Whether a node is a variable of a package, or a package that exports what it
    imports: what a unit of any file can mean by a name (#573)."""
    if kind == NodeKind.SIGNAL.value:
        return attrs.get("shared") == "package"
    return kind == NodeKind.PACKAGE.value and bool(attrs.get("exports"))


def package_nets_edited(
    conn: sqlite3.Connection, file_irs: Iterable[FileIR], dirty_files: set[str]
) -> bool:
    """Whether a file in *dirty_files* declares variables of a package, or did when
    the database behind *conn* was written (#573).

    Every unit that uses the package may then mean another net by the same name, or
    one of another width. The ref index does not tell which units those are, so the
    design is linked as a whole."""
    if any(
        _shares_nets(node.kind.value, node.attrs)
        for ir in file_irs
        if ir.path in dirty_files
        for node in ir.nodes
    ):
        return True
    ordered = sorted(dirty_files)
    for at in range(0, len(ordered), 400):
        some = ordered[at : at + 400]
        marks = ", ".join("?" for _ in some)
        for kind, attrs in conn.execute(
            f"SELECT kind, attrs FROM nodes WHERE (unit IN ({marks}) OR file IN ({marks})) "
            "AND kind IN (?, ?)",
            (*some, *some, NodeKind.SIGNAL.value, NodeKind.PACKAGE.value),
        ):
            if ('"shared"' in attrs or '"exports"' in attrs) and _shares_nets(
                kind, json.loads(attrs)
            ):
                return True
    return False


def _package_constants(rows: Iterable[tuple[str, str, str]]) -> set[tuple[str, str]]:
    """``(package, name)`` of the parameters and enum members of packages among the
    nodes *rows*, ``(kind, name, qualified name)``, and ``(package, "")`` of each
    package."""
    rows = list(rows)
    packages = {name for kind, name, _qualified in rows if kind == NodeKind.PACKAGE.value}
    out = {(package, "") for package in packages}
    for kind, name, qualified in rows:
        package, _dot, rest = qualified.partition(".")
        if kind in _CONSTANT_KINDS and rest and package in packages:
            out.add((package, name))
    return out


_CONSTANT_KINDS = (NodeKind.PARAMETER.value, NodeKind.ENUM_MEMBER.value)


def package_constants_edited(
    conn: sqlite3.Connection, file_irs: Iterable[FileIR], dirty_files: set[str]
) -> bool:
    """Whether the files *dirty_files* no longer declare a package or a constant of one
    that they did when the database behind *conn* was written, or declare one that a
    name in another file may mean (#587). A name is a constant or a net by that. A
    new value needs no link."""
    kinds = (NodeKind.PACKAGE.value, *_CONSTANT_KINDS)
    now = _package_constants(
        (node.kind.value, node.name, node.qualified_name)
        for ir in file_irs
        for node in ir.nodes
        if node.kind.value in kinds and (ir.path in dirty_files or node.file in dirty_files)
    )
    held: list[tuple[str, str, str]] = []
    ordered = sorted(dirty_files)
    for at in range(0, len(ordered), 400):
        some = ordered[at : at + 400]
        held += conn.execute(
            f"SELECT kind, name, qualified_name FROM nodes WHERE kind IN ({_marks(kinds)}) "
            f"AND (unit IN ({_marks(some)}) OR file IN ({_marks(some)}))",
            (*kinds, *some, *some),
        )
    before = _package_constants(held)
    if before - now:
        return True
    for package, name in sorted(now - before):
        if not name:
            wanted, sought = [NodeKind.PACKAGE.value], package
        else:  # the net that stands for a name that nothing declares, or another constant
            wanted, sought = [NodeKind.SIGNAL.value, *_CONSTANT_KINDS], name
        for kind, qualified, attrs in conn.execute(
            "SELECT kind, qualified_name, attrs FROM nodes "
            f"WHERE kind IN ({_marks(wanted)}) AND name = ?",
            (*wanted, sought),
        ):
            if kind == NodeKind.SIGNAL.value:
                if json.loads(attrs).get("unresolved"):
                    return True
            elif kind == NodeKind.PACKAGE.value or qualified.partition(".")[0] != package:
                return True
    return False


def named_units_edited(
    conn: sqlite3.Connection,
    file_irs: Iterable[FileIR],
    dirty_files: set[str],
    ref_records: Iterable[RefRecord],
) -> bool:
    """Whether a file in *dirty_files* declares or instantiates a unit that a
    hierarchical name led through, or did when the database behind *conn*, with the
    ref index *ref_records*, was written (#571): the name may mean another net now."""
    through: set[str] = set()
    for (attrs,) in conn.execute(
        "SELECT attrs FROM nodes WHERE kind = ? AND attrs LIKE '%\"through\"%'",
        (NodeKind.SIGNAL.value,),
    ):
        through.update(json.loads(attrs).get("through", ()))
    if not through:
        return False
    if any(
        ref.file in dirty_files
        and ref.edge_kind is EdgeKind.INSTANTIATES
        and ref.target_name in through
        for ref in ref_records
    ):
        return True
    for ir in file_irs:
        if ir.path in dirty_files and (
            any(node.kind in MODULE_KINDS and node.name in through for node in ir.nodes)
            or any(
                ref.edge_kind is EdgeKind.INSTANTIATES and ref.target_name in through
                for ref in ir.unresolved_refs
            )
        ):
            return True
    return any(
        name in through and (unit in dirty_files or file in dirty_files)
        for name, unit, file in conn.execute(
            f"SELECT name, unit, file FROM nodes WHERE kind IN ({_marks(MODULE_KINDS)})",
            sorted(kind.value for kind in MODULE_KINDS),
        )
    )


def bus_ports_edited(
    conn: sqlite3.Connection, file_irs: Iterable[FileIR], dirty_files: set[str]
) -> bool:
    """Whether the direction of a port ``bif b`` behind another one may change (#542): it
    is in one of *dirty_files*, or one of them, now or when the database behind *conn* was
    written, makes ``bif`` an interface or none."""
    dirty = [
        node
        for ir in file_irs
        for node in ir.nodes
        if ir.path in dirty_files or node.file in dirty_files
    ]
    edited = {str(n.attrs["type_text"]) for n in dirty if "inherited_direction" in n.attrs}
    others = {
        str(json.loads(attrs)["type_text"])
        for (attrs,) in conn.execute(
            "SELECT attrs FROM nodes WHERE kind = ? AND attrs LIKE '%\"inherited_direction\"%'",
            (NodeKind.PORT.value,),
        )
    }
    if not edited and not others:
        return False
    now = {node.name for node in dirty if node.kind is NodeKind.INTERFACE}
    clean: set[str] = set()
    before: set[str] = set()
    for name, unit, file in conn.execute(
        "SELECT name, unit, file FROM nodes WHERE kind = ?", (NodeKind.INTERFACE.value,)
    ):
        (before if unit in dirty_files or file in dirty_files else clean).add(name)
    return not edited.isdisjoint(now | clean) or not others.isdisjoint(now ^ before)


def _marks(values: Collection[object]) -> str:
    return ", ".join("?" for _ in values)


def incremental_link_safe(enrich: bool, has_vhdl: bool, has_binds: bool) -> str | None:
    """Reason the incremental linker must defer to a full re-link, or None.

    The SV MVP (#64-B) does not yet model VHDL library/architecture/config
    scoping, SV bind / VHDL configuration binding state, or enrichment, so
    those fall back to a full (still parse-incremental) re-link.

    Flow scripts (SDC/XDC/UPF/Tcl, Perl, SLN) and cocotb tests no longer force a
    fallback (#90): their refs are cross-file by construction, so the incremental
    linker re-resolves *all* of them on every update (see
    :data:`SCRIPT_LANGUAGES`), and the SDC ``create_clock`` CLOCKED_BY upgrade is
    recomputed design-wide after the link.
    """
    if enrich:
        return "enrichment is not incremental"
    if has_vhdl:
        return "VHDL incremental link not supported yet"
    if has_binds:
        return "bind/configuration directives not supported yet"
    return None


#: Languages whose units' pass-2 refs are re-resolved on *every* incremental
#: update (#90). Their refs (SDC/UPF CONSTRAINS, Tcl/Perl REFERENCES_FILE /
#: GENERATED_FROM, SLN INVOKES/TEST_COVERS, cocotb ``dut.<signal>``) target
#: ports/signals/instances/files by name across files — kinds the
#: :func:`affected_clean_refs` definition index does not track — so rather than
#: model each dependency they are treated as always live. They are few relative
#: to the HDL refs, so this costs little next to a full re-link.
SCRIPT_LANGUAGES = frozenset({Language.TCL, Language.PERL, Language.SLN, Language.PYTHON})


def always_live_srcs(
    ref_records: Iterable[RefRecord],
    script_files: set[str],
    generated_targets: Iterable[str],
    stored_srcs: Iterable[tuple[str, str]],
    dirty_files: set[str],
) -> tuple[set[str], set[str]]:
    """Clean srcs the incremental linker must re-resolve regardless of ΔNames (#90).

    Returns ``(srcs, files)``: every ref src in a clean *script_files* unit; the
    FILE node of each clean generated file a Perl ``GENERATED_FROM`` ref targets
    (that edge is emitted reversed, generated file → script, so the generated
    file owns it); every clean ``(src, owning file)`` in *stored_srcs* (stored
    GENERATED_FROM / SDC-upgraded CLOCKED_BY srcs); and the clean units whose
    refs carry those srcs (their IRs must be decoded on the selective path).
    Srcs owned by a dirty file are excluded — that file is re-spliced and
    re-resolved whole. Including a src that no longer exists is harmless.
    """
    records = list(ref_records)
    srcs = {r.src_id for r in records if r.file in script_files and r.file not in dirty_files}
    srcs |= {file_node_id(t) for t in generated_targets if t not in dirty_files}
    srcs |= {src for src, file in stored_srcs if file not in dirty_files}
    files = {r.file for r in records if r.src_id in srcs and r.file not in dirty_files}
    return srcs, files


def affected_clean_refs(
    ref_records: Iterable[RefRecord], changed_names: set[DefKey]
) -> set[tuple[str, str, EdgeKind]]:
    """Refs that may resolve differently because a name they target changed.

    Returns ``(file, src_id, edge_kind)`` keys for every ref whose
    ``target_name`` has a changed definition of a kind the ref could resolve
    to. This is the resolution neighborhood the incremental linker must
    re-resolve in addition to the refs in reparsed files.
    """
    kinds_by_name: dict[str, set[NodeKind]] = defaultdict(set)
    for kind, name in changed_names:
        kinds_by_name[name].add(kind)
    affected: set[tuple[str, str, EdgeKind]] = set()
    for rec in ref_records:
        kinds = kinds_by_name.get(rec.target_name)
        if kinds and (ref_target_kinds(rec.edge_kind) & kinds):
            affected.add((rec.file, rec.src_id, rec.edge_kind))
    return affected


#: Non-HDL inputs that still invalidate a build (filelists, config).
EXTRA_SUFFIXES = frozenset({".f", ".vc"})


@dataclass
class ChangeSet:
    """Hash-diff of the stored file table against the current tree."""

    changed: list[str] = field(default_factory=list)
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.changed or self.added or self.removed)


def diff_hashes(stored: Mapping[str, str], current: Mapping[str, str]) -> ChangeSet:
    """Compare content hashes by relpath (skipped files hash equal-empty)."""
    return ChangeSet(
        changed=sorted(p for p, h in current.items() if p in stored and stored[p] != h),
        added=sorted(p for p in current if p not in stored),
        removed=sorted(p for p in stored if p not in current),
    )


def _file_relpath(node_id: str) -> str | None:
    if node_id.startswith(_FILE_ID_PREFIX):
        return node_id[len(_FILE_ID_PREFIX) :]
    return None


def dirty_closure(graph: nx.MultiDiGraph, seeds: Mapping[str, str]) -> dict[str, str]:
    """Expand *seeds* (relpath -> reason) through include/macro dependents.

    Returns seeds plus every transitively dependent file, each mapped to the
    reason it must be re-parsed.
    """
    dirty = dict(seeds)
    pending = list(seeds)
    while pending:
        relpath = pending.pop()
        file_id = _FILE_ID_PREFIX + relpath
        if file_id not in graph:
            continue
        dependents: list[tuple[str, str]] = []
        for src, _, data in graph.in_edges(file_id, data=True):
            if data["kind"] is EdgeKind.INCLUDES:
                includer = _file_relpath(src)
                if includer is not None:
                    dependents.append((includer, f"includes {relpath}"))
        for _, macro_id, data in graph.out_edges(file_id, data=True):
            if data["kind"] is not EdgeKind.DEFINES_MACRO:
                continue
            macro_name = graph.nodes[macro_id]["name"]
            for user, _, use in graph.in_edges(macro_id, data=True):
                if use["kind"] is EdgeKind.USES_MACRO:
                    user_rel = _file_relpath(user)
                    if user_rel is not None:
                        dependents.append((user_rel, f"uses `{macro_name}"))
        for dep, reason in dependents:
            if dep not in dirty:
                dirty[dep] = reason
                pending.append(dep)
    return dirty


def newly_resolvable_includes(graph: nx.MultiDiGraph, added: Iterable[str]) -> dict[str, str]:
    """Files whose unresolved ``\\`include`` may now resolve to an added file."""
    added = list(added)
    if not added:
        return {}
    dirty: dict[str, str] = {}
    for node_id, data in graph.nodes(data=True):
        if data["kind"] is not NodeKind.INCLUDE_FILE or not data["attrs"].get("unresolved"):
            continue
        path_text = data["name"]
        if not any(a == path_text or a.endswith("/" + path_text) for a in added):
            continue
        for src, _, edge in graph.in_edges(node_id, data=True):
            if edge["kind"] is EdgeKind.INCLUDES:
                includer = _file_relpath(src)
                if includer is not None:
                    dirty.setdefault(includer, f"include {path_text!r} now resolvable")
    return dirty


def is_build_input(relpath: str, suffixes: frozenset[str]) -> bool:
    """True for paths whose change can invalidate a build (HDL/.f/config)."""
    path = Path(relpath)
    return path.suffix in suffixes or path.suffix in EXTRA_SUFFIXES or path.name == CONFIG_FILENAME


def reject_option_like_ref(ref: str, tool: str) -> None:
    """Guard against argument injection via a VCS ref/revision.

    The ref is passed to ``git``/``svn`` as a positional argument, but a value
    that begins with ``-`` (e.g. ``--output=…``, ``-G<regex>``) would be parsed
    as an *option* instead of a revision. No legal git refname or svn revision
    begins with ``-``, so reject such values rather than hand them to the tool.
    Raises ``RuntimeError`` (the same error type the backends already normalize
    failures to) so the CLI maps it to its "error" exit code.
    """
    if not ref or ref.startswith("-"):
        raise RuntimeError(f"{tool}: refusing ref {ref!r}: looks like an option, not a revision")


def detect_git_changes(base: Path, ref: str, suffixes: frozenset[str]) -> ChangeSet:
    """Diff the working tree against *ref*, filtered to build inputs.

    Raises ``RuntimeError`` when *ref* looks like an option, when git is
    unavailable, or when *base* is not inside a work tree.
    """
    reject_option_like_ref(ref, "git")
    try:
        diff = subprocess.run(
            ["git", "diff", "--name-status", ref, "--"],
            cwd=base,
            capture_output=True,
            text=True,
            check=True,
        )
        untracked = subprocess.run(
            ["git", "ls-files", "--others", "--exclude-standard"],
            cwd=base,
            capture_output=True,
            text=True,
            check=True,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("git executable not found") from exc
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(exc.stderr.strip() or "git diff failed") from exc

    changes = ChangeSet()
    for line in diff.stdout.splitlines():
        status, _, rest = line.partition("\t")
        if not rest:
            continue
        # Renames/copies (R100\told\tnew) list old then new path.
        paths = rest.split("\t")
        if status.startswith(("R", "C")) and len(paths) == 2:
            old, new = paths
            if is_build_input(old, suffixes):
                changes.removed.append(old)
            if is_build_input(new, suffixes):
                changes.added.append(new)
            continue
        path = paths[0]
        if not is_build_input(path, suffixes):
            continue
        if status.startswith("A"):
            changes.added.append(path)
        elif status.startswith("D"):
            changes.removed.append(path)
        else:
            changes.changed.append(path)
    changes.added.extend(p for p in untracked.stdout.splitlines() if is_build_input(p, suffixes))
    for bucket in (changes.changed, changes.added, changes.removed):
        bucket.sort()
    return changes
