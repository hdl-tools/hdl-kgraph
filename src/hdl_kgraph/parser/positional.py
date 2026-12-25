"""Which port a positional connection binds to when `` `ifdef `` branches are kept.

In both-branches mode the connection list of an instance and the port list of
its module hold the code of every branch. :func:`bind_positional` tells what each
connection binds to, in the compile that reads it (#487, #579).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import product
from typing import Any

from hdl_kgraph.parser.base import match_positional
from hdl_kgraph.parser.preprocessor import BranchTest, same_compile

#: The `` `ifdef `` branches a connection or port is in, inside its instance or
#: design unit, outermost first. Empty: every compile that reads that reads it.
Branches = tuple[BranchTest, ...]
#: The conditions of an `` `ifdef `` tree of which each combination is looked at.
_MAX_CONDITIONS = 6


def own_branches(outer: Sequence[BranchTest], branches: Sequence[BranchTest]) -> Branches:
    """What *branches* depend on inside code of the branches *outer*, with the
    defaults of a compile that reads *outer*."""
    if tuple(branches[: len(outer)]) == tuple(outer):
        branches = branches[len(outer) :]
    assumed = {test.condition: test.holds for test in outer if test.condition}
    return tuple(
        test._replace(default=assumed.get(test.condition, test.default)) for test in branches
    )


def stored_branches(branches: Branches) -> list[list[Any]]:
    """*branches* as an attr holds them."""
    return [list(test) for test in branches]


def read_branches(stored: Iterable[Sequence[Any]] | None) -> Branches:
    """The inverse of :func:`stored_branches`; empty for an attr that is not there."""
    return tuple(BranchTest(*test) for test in stored or ())


@dataclass(frozen=True)
class Copy:
    """One declaration of a port in the port list of its design unit."""

    branches: Branches
    place: tuple[int, ...]  # sorts as the declarations stand in the source


def declared_copies(ports: Iterable[Mapping[str, Any]]) -> list[list[Copy]]:
    """The declarations of each port, from the attrs of the *ports* in order:
    one per `` `ifdef `` branch that has it (``branches``)."""
    out: list[list[Copy]] = []
    for index, attrs in enumerate(ports):
        stored = attrs.get("branches") or [[(), attrs.get("index", index)]]
        out.append(
            [
                # The one the node is made from stands behind the others there.
                Copy(
                    read_branches(tests),
                    (place[0], 0, place[1]) if isinstance(place, list) else (place, 1),
                )
                for tests, place in stored
            ]
        )
    return out


def is_skipped(branches: Sequence[BranchTest]) -> bool:
    """Whether a compile without defines does not read *branches*."""
    return not same_compile((), branches)


def covers_every_compile(each: Sequence[Sequence[BranchTest]]) -> bool:
    """Whether every compile reads one of the branches *each* (``()``: all of them do):
    those of an `` `ifdef `` and its `` `else ``. False with more than six conditions."""
    names = sorted({test.condition for here in each for test in here if test.condition})
    if len(names) > _MAX_CONDITIONS:
        return False
    return all(
        any(
            all(
                (defined[test.condition] if test.condition else test.default) == test.holds
                for test in here
            )
            for here in each
        )
        for defined in (
            dict(zip(names, values, strict=True))
            for values in product((False, True), repeat=len(names))
        )
    )


def bind_positional(
    connections: Sequence[tuple[Branches, str]],
    declared: Sequence[Sequence[Copy]],
    compiles: Mapping[Branches, Sequence[int | None]] | None = None,
    twins: dict[int, int] | None = None,
) -> list[int | None]:
    """The port each positional connection of an instance binds to, as an index
    into *declared*; None for no port. Parameters bind alike.

    *connections* holds the branches and the expression of each connection, empty
    for a blank, and *declared* the declarations of each port. *compiles* holds, for
    the branches of skipped connections, the list as the compile that reads them has
    it: indexes into *connections*, None for a blank. Without it these are the
    connections of that compile, none of them blank (parameters).

    What a compile without defines reads binds as in :func:`match_positional`. A
    connection of a skipped branch binds to its port in the compile that reads its
    branch (#579):

    1. if the others of that compile stay on their ports: it stands *for* one
       of another branch, or its port is of the same branch;
    2. else to the port :func:`match_positional` gives it;
    3. else to that port all the same, if that compile has one for each
       connection.

    One whose expression and port a connection of the compile without defines has
    binds to none; *twins* gets that port (#639).
    """
    skipped = [is_skipped(here) for here, _text in connections]
    texts = [text for _here, text in connections]
    absent = [all(is_skipped(copy.branches) for copy in copies) for copies in declared]
    bound = match_positional(list(zip(skipped, texts, strict=True)), absent)
    if not any(skipped):
        return bound
    selected = {(texts[i], port) for i, port in enumerate(bound) if not skipped[i]}
    # Conditional ports that the unconditional connections need (#487).
    needed = {port for _text, port in selected if port is not None and absent[port]}
    out = list(bound)
    for at, (here, text) in enumerate(connections):
        if not skipped[at] or not text:
            continue
        given = (compiles or {}).get(here) or [
            i for i, (b, _t) in enumerate(connections) if b == here or same_compile(here, b)
        ]
        ports = _ports_of(here, declared, needed)
        matches = match_positional(
            [(False, "" if i is None else texts[i]) for i in given],
            [not has for _place, _port, has in ports],
        )
        own = {
            i: None if k is None else ports[k][1]
            for i, k in zip(given, matches, strict=True)
            if i is not None
        }
        stay = all(port == bound[i] for i, port in own.items() if not skipped[i])
        fits = None not in own.values()
        if own.get(at) is not None and (stay or (fits and bound[at] is None)):
            out[at] = own[at]
        port = out[at]
        if port is not None and (text, port) in selected:
            out[at] = None
            if twins is not None:
                twins[at] = port
    return out


def _ports_of(
    here: Branches, declared: Sequence[Sequence[Copy]], needed: set[int]
) -> list[tuple[tuple[int, ...], int, bool]]:
    """``(place, port, has)`` for each port, in the order in which the compile
    that reads the branch *here* has them; *has*: whether it has that port."""
    out: list[tuple[tuple[int, ...], int, bool]] = []
    for port, copies in enumerate(declared):
        there = [copy.place for copy in copies if same_compile(here, copy.branches)]
        place = there[0] if there else copies[-1].place
        out.append((place, port, bool(there) or port in needed))
    return sorted(out)
