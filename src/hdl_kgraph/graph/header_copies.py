"""One copy of a header's nodes per like-named module (#512).

A node id holds the file its text stands in, the module's *name* and its own:
``cap.svh::process:top.always@1``. When two files define a module ``top`` and
include ``cap.svh`` in it, both units emit that id for two different processes.
Stored once, the process belongs to one of the modules only, and a crossing in
the other is lost.

Pass 1 sees one file at a time, so pass 2 tells them apart, before it links: an
id that units declare in more than one module gets the module's file appended in
each of them (:func:`hdl_kgraph.ids.header_copy_id`). Every other id stays as
pass 1 wrote it, and so do the stored parse results: whether an id is shared
depends on the other files.

A full link has every unit at hand (:func:`split_header_copies`). An ``update``
on the bounded path does not: :class:`StoredCopies` finds the units that matter
in the database and decodes only those. With both, an edit that makes an id
shared, or ends it, changes the ids in the unchanged file too, which must then
be linked again like a changed one (``stale``).
"""

from __future__ import annotations

import contextlib
import functools
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Callable, Container, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from hdl_kgraph.ids import header_copy_id, is_header_copy
from hdl_kgraph.parser.base import FileIR
from hdl_kgraph.schema import EdgeKind, NodeKind

#: The scopes the names of a header's code resolve in. (A package's names are
#: found by the package's name, so a shared copy hides nothing.)
MODULE_KINDS = frozenset({NodeKind.MODULE, NodeKind.INTERFACE, NodeKind.PROGRAM})

_KIND_VALUES = tuple(sorted(kind.value for kind in MODULE_KINDS))


def _modules(ir: FileIR) -> dict[str, str]:
    """id -> name of the modules *ir* declares."""
    return {node.id: node.name for node in ir.nodes if node.kind in MODULE_KINDS}


def _homes(ir: FileIR, names: Container[str]) -> dict[str, str]:
    """id -> the outermost module that holds it, for each node of *ir* inside a
    module whose name is one of *names*."""
    modules = _modules(ir)
    if not any(name in names for name in modules.values()):
        return {}
    parent = {e.dst: e.src for e in ir.local_edges if e.kind is EdgeKind.DECLARES}
    known: dict[str, str | None] = {}

    def home(node_id: str) -> str | None:
        """The outermost module among *node_id* and what holds it."""
        path: list[str] = []
        current: str | None = node_id
        found: str | None = None
        while current is not None and current not in path:
            if current in known:
                found = known[current]
                break
            path.append(current)
            current = parent.get(current)
        for step in reversed(path):
            if found is None and step in modules:
                found = step
            known[step] = found
        return found

    out: dict[str, str] = {}
    for node in ir.nodes:
        top = home(node.id)
        if top is not None and top != node.id and modules[top] in names:
            out[node.id] = top
    return out


def _shared(homes: Iterable[Mapping[str, str]]) -> set[str]:
    """The ids that stand in more than one module."""
    first: dict[str, str] = {}
    shared: set[str] = set()
    for unit in homes:
        for node_id, home in unit.items():
            if first.setdefault(node_id, home) != home:
                shared.add(node_id)
    return shared


def _renamed(ir: FileIR, homes: Mapping[str, str], shared: Container[str]) -> FileIR:
    """*ir* with its *shared* ids told apart; *ir* itself when it has none."""
    ids = {n: header_copy_id(n, home) for n, home in homes.items() if n in shared}
    if not ids:
        return ir
    return replace(
        ir,
        nodes=[replace(n, id=ids[n.id]) if n.id in ids else n for n in ir.nodes],
        local_edges=[
            replace(e, src=ids.get(e.src, e.src), dst=ids.get(e.dst, e.dst))
            if e.src in ids or e.dst in ids
            else e
            for e in ir.local_edges
        ],
        unresolved_refs=[
            replace(r, src_id=ids[r.src_id]) if r.src_id in ids else r for r in ir.unresolved_refs
        ],
    )


def header_copy_ids(ir: FileIR) -> set[str]:
    """The ids the nodes of *ir* have where another unit holds them too."""
    homes = _homes(ir, set(_modules(ir).values()))
    return {header_copy_id(node_id, home) for node_id, home in homes.items()}


def _several(modules: Iterable[tuple[str, str]]) -> set[str]:
    """The names of which *modules*, (id, name), has more than one."""
    ids: defaultdict[str, set[str]] = defaultdict(set)
    for node_id, name in modules:
        ids[name].add(node_id)
    return {name for name, found in ids.items() if len(found) > 1}


def split_header_copies(file_irs: Sequence[FileIR]) -> list[FileIR]:
    """*file_irs*, every unit of the design, with the shared ids told apart.

    A unit without one is returned as it is, and no IR is changed in place."""
    names = _several(item for ir in file_irs for item in _modules(ir).items())
    if not names:
        return list(file_irs)
    homes = [_homes(ir, names) for ir in file_irs]
    shared = _shared(homes)
    return [_renamed(ir, own, shared) for ir, own in zip(file_irs, homes, strict=True)]


def stale_units(
    file_irs: Iterable[FileIR],
    dirty: Container[str],
    stored_modules: Iterable[tuple[str, str]],
    stored: Callable[[set[str]], Container[str]],
) -> dict[str, str]:
    """The clean units of *file_irs*, as :func:`split_header_copies` returned
    them, some id of which is not in the database, with the reason: before the
    edit the id was shared and now it is not, or the other way round.

    *stored_modules* are the (id, name) of the modules in the database, and
    *stored* gives, of some ids, those that are in it."""
    irs = list(file_irs)
    names = _several(stored_modules) | _several(i for ir in irs for i in _modules(ir).items())
    if not names:
        return {}
    return _stale({ir.path: _homes(ir, names) for ir in irs if ir.path not in dirty}, stored)


def _stale(
    homes: Mapping[str, Mapping[str, str]], stored: Callable[[set[str]], Container[str]]
) -> dict[str, str]:
    """The units of *homes*, unit -> id -> module, with an id that is not *stored*."""
    known = stored({node_id for own in homes.values() for node_id in own})
    stale: dict[str, str] = {}
    for unit, own in homes.items():
        for node_id, home in own.items():
            if node_id not in known:
                stale[unit] = _why_stale(home, node_id)
                break
    return stale


def _why_stale(home: str, node_id: str) -> str:
    header = node_id.partition("::")[0]
    name = home.partition("::")[2].partition(":")[2].partition("@")[0]
    if node_id.endswith(header_copy_id("", home)):
        return f"another module {name} includes {header} too"
    return f"no other module {name} includes {header} any more"


def _query_in(conn: sqlite3.Connection, sql: str, values: Iterable[str]) -> Iterator[tuple]:
    """The rows of *sql* with its ``{}`` an IN list of *values*, in chunks."""
    items = sorted(values)
    for start in range(0, len(items), 900):
        chunk = items[start : start + 900]
        yield from conn.execute(sql.format(", ".join("?" for _ in chunk)), chunk)


_MODULE_ROWS = (
    "SELECT id, name, file FROM nodes WHERE kind IN "
    f"({', '.join(repr(kind) for kind in _KIND_VALUES)}) AND unit != ''"
)
#: The names several of them have.
_REPEATED_NAMES = f"SELECT name FROM ({_MODULE_ROWS}) GROUP BY name HAVING COUNT(*) > 1"


def stored_modules(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """The (id, name) of the modules in the database."""
    return [(node_id, name) for node_id, name, _ in conn.execute(_MODULE_ROWS)]


def stored_ids(conn: sqlite3.Connection, ids: set[str]) -> set[str]:
    """Those of *ids* that are in the database."""
    return {row[0] for row in _query_in(conn, "SELECT id FROM nodes WHERE id IN ({})", ids)}


@dataclass
class _Group:
    """The units of the like-named modules of one name."""

    #: The ids more than one of the modules holds.
    shared: set[str]
    #: The clean units that may hold one: the module of each of their nodes.
    homes: dict[str, dict[str, str]]


class StoredCopies:
    """What :func:`split_header_copies` and :func:`stale_units` do, for an
    ``update`` that has only the units it parsed (*fresh*, of *dirty*).

    The other units are found in the database: like-named modules, and of those
    only the ones that include a header which declares something in a module of
    that name. *included* lists the headers each clean unit includes; *decode*
    gives its stored IR. A design without such modules costs one query."""

    def __init__(
        self,
        db_path: Path,
        fresh: Sequence[FileIR],
        dirty: set[str],
        included: Mapping[str, Iterable[str]],
        decode: Callable[[str], FileIR | None],
    ) -> None:
        self._db_path, self._fresh, self._dirty = db_path, fresh, dirty
        self._included, self._decode = included, decode
        new = [item for ir in fresh for item in _modules(ir).items()]
        with self._connect() as conn:
            twice = {name for (name,) in conn.execute(_REPEATED_NAMES)}
            rows = list(
                _query_in(conn, f"{_MODULE_ROWS} AND name IN ({{}})", twice | {n for _, n in new})
            )
        #: The names more than one module has, before the edit or after it.
        self.names = _several([*((node_id, name) for node_id, name, _ in rows), *new])
        #: name -> the files such a module stands in.
        self._module_files: defaultdict[str, set[str]] = defaultdict(set)
        for _, name, file in rows:
            self._module_files[name].add(file)
        self._fresh_homes = {ir.path: _homes(ir, self.names) for ir in fresh} if self.names else {}
        self._groups: dict[str, _Group] = {}
        self._held: dict[str, set[str]] = {}
        self._units_of: dict[str, set[str]] | None = None

    def _connect(self) -> contextlib.closing[sqlite3.Connection]:
        return contextlib.closing(sqlite3.connect(f"file:{self._db_path}?mode=ro", uri=True))

    def _under(self, qualified: str) -> set[str]:
        """The :attr:`names` that are the first steps of a qualified name."""
        steps = qualified.split(".")
        return {".".join(steps[:n]) for n in range(1, len(steps))} & self.names

    @functools.cached_property
    def _before(self) -> dict[str, set[str]]:
        """name -> the files that declared something in a module of that name
        through a unit that is dirty now."""
        sql = "SELECT qualified_name, file FROM nodes WHERE unit IN ({})"
        files: defaultdict[str, set[str]] = defaultdict(set)
        with self._connect() as conn:
            for qualified, file in _query_in(conn, sql, self._dirty):
                for name in self._under(qualified):
                    files[name].add(file)
        return files

    def _holds(self, file: str, name: str) -> bool:
        """Whether *file* declares something in a module *name*, as stored."""
        if file not in self._held:
            sql = "SELECT DISTINCT qualified_name FROM nodes WHERE file = ?"
            with self._connect() as conn:
                names = [row[0] for row in conn.execute(sql, (file,))]
            self._held[file] = set().union(*map(self._under, names))
        return name in self._held[file]

    def _clean_units(self, name: str) -> set[str]:
        """The clean units with a module *name* that include a header."""
        if self._units_of is None:
            self._units_of = defaultdict(set)
            for unit, headers in self._included.items():
                for file in (unit, *headers) if headers else ():
                    self._units_of[file].add(unit)
        return set().union(*(self._units_of.get(f, ()) for f in self._module_files[name]))

    def _group(self, name: str) -> _Group:
        if name in self._groups:
            return self._groups[name]
        # Which files each unit has, and which of them could hold a shared id.
        files = {unit: {unit, *self._included[unit]} for unit in self._clean_units(name)}
        new = [homes for homes in self._fresh_homes.values() if homes]
        fresh_files = [
            {n.file for n in ir.nodes if n.id in homes and _named(homes[n.id], name)}
            for ir, homes in zip(self._fresh, self._fresh_homes.values(), strict=True)
            if homes
        ]
        count: Counter[str] = Counter()
        for own in (*files.values(), *fresh_files, self._before.get(name, ())):
            count.update(set(own))
        common = {
            file
            for file, units in count.items()
            if units > 1 and (self._holds(file, name) or any(file in own for own in fresh_files))
        }
        homes = {
            unit: _homes(ir, {name})
            for unit, own in sorted(files.items())
            if not common.isdisjoint(own) and (ir := self._decode(unit)) is not None
        }
        group = _Group(_shared([*new, *homes.values()]), homes)
        self._groups[name] = group
        return group

    def rename(self, ir: FileIR) -> FileIR:
        """*ir*, one unit as pass 1 read it, with its shared ids told apart."""
        if not self.names:
            return ir
        homes = self._fresh_homes.get(ir.path)
        if homes is None:
            homes = _homes(ir, self.names)
        modules = _modules(ir)
        shared: set[str] = set()
        for name in sorted({modules[home] for home in homes.values()}):
            shared |= self._group(name).shared
        return _renamed(ir, homes, shared)

    def stale(self) -> dict[str, str]:
        """The clean units some id of which is no longer the one stored, with
        the reason (see :func:`stale_units`)."""
        if not self.names:
            return {}
        touched = set(self._before) | {
            name for ir in self._fresh for name in _modules(ir).values() if name in self.names
        }
        homes: defaultdict[str, dict[str, str]] = defaultdict(dict)
        for name in sorted(touched):
            group = self._group(name)
            for unit, own in group.homes.items():
                homes[unit].update(
                    (header_copy_id(n, home) if n in group.shared else n, home)
                    for n, home in own.items()
                )
        with self._connect() as conn:
            return _stale(homes, functools.partial(stored_ids, conn))


def _named(home: str, name: str) -> bool:
    """Whether the module id *home* is that of a module *name*."""
    rest = home.partition("::")[2].partition(":")[2]
    return rest == name or rest.startswith(f"{name}@")


def shared_header_warnings(conn: sqlite3.Connection) -> list[str]:
    """One warning per module name that several files define with one header in
    the module: each is analysed, though a compile takes only one."""
    rows = conn.execute(
        "WITH RECURSIVE tops(id, name) AS ("
        f" SELECT id, name FROM ({_MODULE_ROWS}) WHERE name IN ({_REPEATED_NAMES})"
        "), held(top, id) AS ("
        " SELECT id, id FROM tops"
        " UNION SELECT h.top, e.dst FROM held h"
        " JOIN edges e ON e.src = h.id AND e.kind = ?"
        ") SELECT t.name, t.id, n.id, n.file FROM held h"
        " JOIN tops t ON t.id = h.top JOIN nodes n ON n.id = h.id",
        (EdgeKind.DECLARES.value,),
    )
    found: defaultdict[str, tuple[set[str], set[str]]] = defaultdict(lambda: (set(), set()))
    for name, top, node_id, file in rows:
        if is_header_copy(node_id) and node_id.endswith(header_copy_id("", top)):
            modules, headers = found[name]
            modules.add(top.partition("::")[0])
            headers.add(file)
    return [
        f"module {name!r} is defined in {_listed(modules)}, each with {_listed(headers)} included "
        "in it: every one is analysed, though a compile takes only one; leave the others out of "
        "the build (`exclude`, or a filelist)"
        for name, (modules, headers) in sorted(found.items())
    ]


def _listed(files: set[str], limit: int = 4) -> str:
    """*files* in a sentence, the first *limit* by name."""
    shown = sorted(files)[:limit]
    more = len(files) - len(shown)
    if more:
        return f"{', '.join(shown)} and {more} more"
    return " and ".join(filter(None, (", ".join(shown[:-1]), shown[-1])))
