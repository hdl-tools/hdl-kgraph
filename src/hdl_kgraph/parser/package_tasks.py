"""What pass 1 keeps of a package's tasks and functions for the calls in other files
(#284, #576)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any, NamedTuple

from hdl_kgraph.parser.positional import Branches, read_branches, stored_branches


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


class PackageTask(NamedTuple):
    """One declaration of a package task or function, as calls in other files see it."""

    #: Its ``inline_source``, if a call may inline it (#284).
    text: str = ""
    #: The `` `ifdef `` branches it is in: a compile has it if it reads them (#575).
    branches: Branches = ()
    formals: tuple[Formal, ...] = ()
    #: What the code of skipped branches that *text* leaves out moves, per statement.
    skipped: tuple[Moved, ...] = ()

    @classmethod
    def of(cls, attrs: Mapping[str, Any]) -> PackageTask:
        """That of a TASK or FUNCTION node with the *attrs*."""
        return cls(
            attrs.get("inline_source") or "",
            read_branches(attrs.get("branches")),
            tuple(read_formals(attrs.get("arguments") or ())),
            tuple((tuple(w), tuple(r)) for w, r in attrs.get("skipped_code") or ()),
        )

    @property
    def moves(self) -> bool:
        """Whether a call of it does more than to read its arguments, which is what
        a call of an unknown name does."""
        return bool(self.text) or any(f.direction != "input" for f in self.formals)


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
