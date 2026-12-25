"""What pass 1 keeps of the tasks and functions of a package for the calls in other files
(#284, #576), and of those of a design unit for calls through an instance or an interface
port of it (``b.put(x)``, #721)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any, NamedTuple

from hdl_kgraph.parser.positional import Branches, read_branches, stored_branches
from hdl_kgraph.schema import NodeKind

#: The nodes whose ``task_calls`` name the subroutines of other files that they looked
#: up: a process, and a design unit for its other expressions (#704).
CALLER_KINDS = (NodeKind.PROCESS, NodeKind.MODULE, NodeKind.INTERFACE, NodeKind.PROGRAM)


#: Between the path and the subroutine of a call through an instance: ``b|@bif.put``.
CALL_PATH_SEP = "|"


#: The nodes that calls and events in other files may name.
CALLED_KINDS = (NodeKind.TASK, NodeKind.FUNCTION, NodeKind.CLOCKING_BLOCK)


def has_facts(attrs: Mapping[str, Any]) -> bool:
    """Whether a node of :data:`CALLED_KINDS` with the *attrs* has facts for other files."""
    return "arguments" in attrs or "event" in attrs


def task_key(qualified: str, attrs: Mapping[str, Any]) -> str:
    """By what a call finds the TASK or FUNCTION node *qualified* with the *attrs*:
    ``pkg.name``, or ``@bif.name`` for one of a design unit."""
    return f"@{qualified}" if attrs.get("of_unit") else qualified


class Formal(NamedTuple):
    """An argument a task or function declares."""

    name: str
    direction: str
    #: From an `` `ifdef `` branch that a compile without defines skips, though
    #: it reads the subroutine (#510).
    conditional: bool = False
    branches: Branches = ()  # what the branches it is in depend on


#: The names a statement writes, and those it reads.
Moved = tuple[tuple[str, ...], tuple[str, ...]]


class SharedUse(NamedTuple):
    """The variables of packages (``pk::v``) that the body of a package subroutine
    reads and writes (#704), and those of them that it does in a compile without
    defines too. That of a design unit also uses nets of the unit: ``.d`` (#721)."""

    reads: tuple[str, ...] = ()
    writes: tuple[str, ...] = ()
    sure_reads: tuple[str, ...] = ()
    sure_writes: tuple[str, ...] = ()
    #: The subroutines of other files (:func:`task_key`) it calls, behind the path to
    #: them and :data:`CALL_PATH_SEP`, and whether a compile without defines does.
    calls: tuple[tuple[str, bool], ...] = ()

    @classmethod
    def of(cls, stored: Mapping[str, Any] | None) -> SharedUse:
        """What :meth:`stored` made."""
        held = stored or {}
        reads, writes, sure_reads, sure_writes = (
            tuple(held.get(key) or ()) for key in cls._fields[:4]
        )
        calls = tuple((str(key), bool(sure)) for key, sure in held.get("calls") or ())
        return cls(reads, writes, sure_reads, sure_writes, calls)

    def stored(self) -> dict[str, Any] | None:
        """As an attr of the subroutine: None if it uses nothing."""
        held: dict[str, Any] = {key: list(v) for key, v in self._asdict().items() if v}
        if self.calls:
            held["calls"] = [list(call) for call in self.calls]
        return held or None


class PackageTask(NamedTuple):
    """One declaration of a package task or function, as calls in other files see it."""

    #: Its ``inline_source``, if a call may inline it (#284).
    text: str = ""
    #: The `` `ifdef `` branches it is in: a compile has it if it reads them (#575).
    branches: Branches = ()
    formals: tuple[Formal, ...] = ()
    #: What the code of skipped branches that *text* leaves out moves, per statement.
    skipped: tuple[Moved, ...] = ()
    shared: SharedUse = SharedUse()
    #: Of a clocking block, which ``@(b.cb)`` names: the edges ``(edge, net)`` that its
    #: event waits for (#721). It has nothing else.
    event: tuple[tuple[str, str], ...] = ()

    @classmethod
    def of(cls, attrs: Mapping[str, Any]) -> PackageTask:
        """That of a TASK, FUNCTION or CLOCKING_BLOCK node with the *attrs*."""
        return cls(
            attrs.get("inline_source") or "",
            read_branches(attrs.get("branches")),
            tuple(read_formals(attrs.get("arguments") or ())),
            tuple((tuple(w), tuple(r)) for w, r in attrs.get("skipped_code") or ()),
            SharedUse.of(attrs.get("shared_use")),
            tuple((str(edge), str(net)) for edge, net in attrs.get("event") or ()),
        )

    @property
    def moves(self) -> bool:
        """Whether a call of it does more than to read its arguments, which is what
        a call of an unknown name does."""
        use = self.shared
        return bool(self.text or self.event or use.reads or use.writes) or any(
            f.direction != "input" for f in self.formals
        )


def stored_formals(formals: Iterable[Formal]) -> list[list[Any]]:
    """*formals* as an attr holds them: ``[name, direction]``, and for one of a
    branch its flag and branches."""
    return [
        [f.name, f.direction, f.conditional, stored_branches(f.branches)]
        if f.branches or f.conditional
        else [f.name, f.direction]
        for f in formals
    ]


def read_formals(stored: Iterable[Sequence[Any]]) -> list[Formal]:
    """The inverse of :func:`stored_formals`."""
    return [
        Formal(name, direction, *((more[0], read_branches(more[1])) if more else ()))
        for name, direction, *more in stored
    ]
