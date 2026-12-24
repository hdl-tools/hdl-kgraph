"""What the truth table of a user-defined primitive (UDP) says about its ports.

:func:`behaviour_of` reads a table (IEEE 1800 §29) as one of :data:`KINDS`, which
the link follows as an ``assign``, a flop or a latch
(:mod:`hdl_kgraph.graph.primitives`, #629).

A sequential table is judged by what it does, not by the names of its inputs:
its output is worked out for each change of one input between 0 and 1, in every
state the table can reach. An ``x`` output says nothing about a real circuit, so
it counts neither for nor against. The clock, the data, the resets and the
notifiers follow from that. What fits no flop or latch is :data:`UNKNOWN`, which
is followed as logic of all inputs.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass
from itertools import product
from typing import Any

#: A combinational table: the output is logic of its inputs, or moves one.
COMBINATIONAL = "combinational"
FLOP = "flop"
LATCH = "latch"
#: A sequential table whose clock or data cannot be told.
UNKNOWN = "unknown"
KINDS = (COMBINATIONAL, FLOP, LATCH, UNKNOWN)

#: More inputs than this are not worked out (IEEE 1800 asks tools for 9).
_MAX_INPUTS = 10

_LEVELS = {
    "0": frozenset("0"),
    "1": frozenset("1"),
    "x": frozenset("x"),
    "?": frozenset("01x"),
    "b": frozenset("01"),
}
_EDGES = {
    "r": frozenset({("0", "1")}),
    "f": frozenset({("1", "0")}),
    "p": frozenset({("0", "1"), ("0", "x"), ("x", "1")}),
    "n": frozenset({("1", "0"), ("1", "x"), ("x", "0")}),
    "*": frozenset((a, b) for a in "01x" for b in "01x" if a != b),
}
#: One input entry: an edge ``(01)``, or a symbol.
_ENTRY_RE = re.compile(r"\(\s*([01x?b])\s*([01x?b])\s*\)|([01x?brfpn*])")


@dataclass(frozen=True)
class Behaviour:
    """What a primitive does. Its ports are counted from 0, the output."""

    kind: str
    #: ``copy``, ``invert`` or ``logic`` of :attr:`data`.
    op: str = "logic"
    data: tuple[int, ...] = ()
    #: The clock of a flop or the enable of a latch, and the edge or level at
    #: which it takes the data: ``posedge``/``negedge``.
    clock: tuple[int, str] | None = None
    #: The inputs that set or reset the state whatever the others do, each with
    #: the edge that makes it active; the first one wins.
    resets: tuple[tuple[int, str], ...] = ()

    def stored(self) -> dict[str, Any]:
        """The ``behaviour`` attr of a PRIMITIVE node."""
        out: dict[str, Any] = {"kind": self.kind, "op": self.op, "data": list(self.data)}
        if self.clock is not None:
            out["clock"] = list(self.clock)
        if self.resets:
            out["resets"] = [list(reset) for reset in self.resets]
        return out

    @classmethod
    def read(cls, attr: Any) -> Behaviour:
        """The inverse of :meth:`stored`."""
        clock = attr.get("clock")
        return cls(
            attr["kind"],
            attr["op"],
            tuple(attr["data"]),
            (clock[0], clock[1]) if clock else None,
            tuple((at, edge) for at, edge in attr.get("resets") or ()),
        )


class _Unclear(Exception):
    """The table is broken, contradicts itself or is too large."""


@dataclass(frozen=True)
class _Row:
    #: Per input, the levels it may have, or None for the input with the edge.
    levels: tuple[frozenset[str] | None, ...]
    edge: frozenset[tuple[str, str]]
    state: frozenset[str] | None  # None in a combinational table
    output: str


def behaviour_of(table: str, inputs: int) -> Behaviour:
    """What *table*, the text between ``table`` and ``endtable`` without comments,
    does with its *inputs* inputs."""
    every = tuple(range(1, inputs + 1))
    try:
        rows = [_row(text, inputs) for text in table.split(";") if text.strip()]
        sequential = {row.state is not None for row in rows}
        if len(sequential) != 1:
            raise _Unclear
        if sequential == {True}:
            return _Sequential(rows, inputs).behaviour()
    except _Unclear:
        # A table that has a state and one that cannot be read look alike here.
        kind = UNKNOWN if table.count(":") > table.count(";") else COMBINATIONAL
        return Behaviour(kind, data=every)
    op = "logic"
    if inputs == 1:
        moves = [
            {row.output for row in rows if (levels := row.levels[0]) and level in levels}
            for level in "01"
        ]
        op = {"0 1": "copy", "1 0": "invert"}.get(
            " ".join("".join(sorted(outputs)) for outputs in moves), op
        )
    return Behaviour(COMBINATIONAL, op, every)


def merged_behaviour(behaviours: Collection[Behaviour], inputs: int) -> Behaviour:
    """The one of *behaviours*, of declarations of one primitive; where they
    differ, logic of the *inputs* inputs, whose state is not known if any has one."""
    if len(behaviours) == 1:
        return next(iter(behaviours))
    combinational = all(b.kind == COMBINATIONAL for b in behaviours)
    kind = COMBINATIONAL if combinational else UNKNOWN
    return Behaviour(kind, data=tuple(range(1, inputs + 1)))


def _row(text: str, inputs: int) -> _Row:
    fields = [field.strip().lower() for field in text.split(":")]
    if len(fields) not in (2, 3):
        raise _Unclear
    entries = _ENTRY_RE.findall(fields[0])
    if len(entries) != inputs or _ENTRY_RE.sub("", fields[0]).strip():
        raise _Unclear
    levels: list[frozenset[str] | None] = []
    edges: list[frozenset[tuple[str, str]]] = []
    for before, after, symbol in entries:
        if before:
            edges.append(
                frozenset((a, b) for a in _LEVELS[before] for b in _LEVELS[after] if a != b)
            )
        elif symbol in _EDGES:
            edges.append(_EDGES[symbol])
        else:
            levels.append(_LEVELS[symbol])
            continue
        levels.append(None)
    state = _LEVELS.get(fields[1]) if len(fields) == 3 else None
    output = fields[-1]
    if (
        len(edges) > 1
        or output not in ("0", "1", "x", "-")
        or (len(fields) == 3 and state is None)
        or (state is None and (edges or output == "-"))
    ):
        raise _Unclear
    return _Row(tuple(levels), edges[0] if edges else frozenset(), state, output)


#: The levels of all inputs, and an input that has just changed to its level.
_Inputs = tuple[int, ...]


@dataclass(frozen=True)
class _Step:
    """One change of an input: the levels behind it, the state before it, and
    the state behind it, None for ``x``."""

    changed: int
    levels: _Inputs
    before: int
    after: int | None


#: The edge that ends at each level.
_TO = (("1", "0"), ("0", "1"))


def _bits(held: Iterable[bool]) -> int:
    return sum(1 << at for at, row in enumerate(held) if row)


class _Sequential:
    """A sequential table, worked out for inputs and states of 0 and 1."""

    def __init__(self, rows: Sequence[_Row], inputs: int) -> None:
        if inputs > _MAX_INPUTS:
            raise _Unclear
        self.inputs = inputs
        # Sets of rows as bits: a table is asked for up to 40000 changes.
        self._outputs = [row.output for row in rows]
        self._level_rows = _bits(not row.edge for row in rows)
        self._at = [
            [_bits(level in (row.levels[i] or ()) for row in rows) for level in "01"]
            for i in range(inputs)
        ]
        self._edge = [
            [_bits(row.levels[i] is None and edge in row.edge for row in rows) for edge in _TO]
            for i in range(inputs)
        ]
        self._state = [_bits(state in (row.state or ()) for row in rows) for state in "01"]
        self.steps = list(self._reachable())

    def after(self, changed: int, levels: _Inputs, before: int) -> int | None:
        """The state once the input *changed* has got its level among *levels*;
        None for ``x``, also where no row tells it. A row without an edge goes
        before one with an edge (§29.8)."""
        others = self._state[before]
        for i, level in enumerate(levels):
            if i != changed:
                others &= self._at[i][level]
        found = others & self._at[changed][levels[changed]] & self._level_rows
        found = found or others & self._edge[changed][levels[changed]]
        outputs = set()
        while found:
            output = self._outputs[(found & -found).bit_length() - 1]
            outputs.add(str(before) if output == "-" else output)
            found &= found - 1
        if len(outputs) > 1:
            raise _Unclear
        output = outputs.pop() if outputs else "x"
        return None if output == "x" else int(output)

    def _reachable(self) -> Iterator[_Step]:
        """Every change in a state the table can get to from an unknown one."""
        pending: list[tuple[_Inputs, int]] = []
        for levels in product((0, 1), repeat=self.inputs):
            for changed in range(self.inputs):
                after = self.after(changed, levels, 0)
                if after is not None and after == self.after(changed, levels, 1):
                    pending.append((levels, after))
        seen = set(pending)
        while pending:
            levels, state = pending.pop()
            for changed in range(self.inputs):
                then = (*levels[:changed], 1 - levels[changed], *levels[changed + 1 :])
                after = self.after(changed, then, state)
                yield _Step(changed, then, state, after)
                if after is not None and (then, after) not in seen:
                    seen.add((then, after))
                    pending.append((then, after))

    def behaviour(self) -> Behaviour:
        idle = {i for i in range(self.inputs) if self._is_idle(i)}
        resets: list[tuple[int, int]] = []
        steps = self.steps
        while found := self._reset(steps, idle | {i for i, _level in resets}):
            resets.append(found)
            steps = [s for s in steps if s.levels[found[0]] != found[1]]
        left = [i for i in range(self.inputs) if i not in idle | {i for i, _level in resets}]
        for judge in (self._flop, self._latch):
            for clock in left:
                for level in (1, 0):
                    taken = judge(steps, clock, level)
                    if taken is None:
                        continue
                    op, data = self._taken(taken, [i for i in left if i != clock])
                    toggles = judge == self._flop and any(
                        s.after not in (None, s.before) for s in taken
                    )
                    if not data and not toggles:
                        continue
                    if not self._decide(taken, data):
                        op, data = "logic", sorted({*left, *idle} - {clock})
                    return Behaviour(
                        FLOP if judge == self._flop else LATCH,
                        op,
                        tuple(i + 1 for i in data),
                        (clock + 1, _EDGE_TO[level]),
                        tuple((i + 1, _EDGE_TO[active]) for i, active in resets),
                    )
        raise _Unclear

    def _is_idle(self, i: int) -> bool:
        """Whether the input *i* has no say in the state: a notifier, whose change
        makes it ``x``, or a supply, without which it is ``x``."""
        for step in self.steps:
            if step.changed == i:
                if step.after not in (None, step.before):
                    return False
            elif step.after is not None:
                other = self.after(step.changed, _flipped(step.levels, i), step.before)
                if other not in (None, step.after):
                    return False
        return True

    def _reset(self, steps: Sequence[_Step], known: set[int]) -> tuple[int, int] | None:
        """An input not in *known* and the level of it that makes the state one
        and the same whatever the others do."""
        for i in range(self.inputs):
            if i in known:
                continue
            for level in (0, 1):
                there = [s for s in steps if s.levels[i] == level and s.after is not None]
                if len({s.after for s in there}) == 1 and any(
                    s.changed == i and s.after != s.before for s in there
                ):
                    return i, level
        return None

    def _flop(self, steps: Sequence[_Step], clock: int, level: int) -> list[_Step] | None:
        """The steps at which the state is taken if *clock* going to *level* is
        what takes it, and nothing else changes it."""
        taken = [s for s in steps if s.changed == clock and s.levels[clock] == level]
        rest = [s for s in steps if s.changed != clock or s.levels[clock] != level]
        if all(s.after in (None, s.before) for s in rest):
            return taken
        return None

    def _latch(self, steps: Sequence[_Step], enable: int, level: int) -> list[_Step] | None:
        """The steps at which the output follows the data if *enable* at *level*
        lets it through, and the state is held at the other one."""
        opened = [s for s in steps if s.levels[enable] == level]
        closed = [s for s in steps if s.levels[enable] != level and s.after is not None]
        if not closed or any(s.after != s.before for s in closed):
            return None
        through: dict[_Inputs, set[int]] = {}
        for step in opened:
            if step.after is not None:
                through.setdefault(step.levels, set()).add(step.after)
        return opened if all(len(states) == 1 for states in through.values()) else None

    @staticmethod
    def _decide(steps: Sequence[_Step], data: Sequence[int]) -> bool:
        """Whether the inputs *data*, and the state before, tell the state after
        *steps*. Not so where two inputs give a state together and ``x`` apart:
        each alone is as idle as a supply. Nor if none does: a table that takes
        only a 1 has the look of one with a supply."""
        after: dict[tuple[tuple[int, ...], int], set[int]] = {}
        for step in steps:
            if step.after is not None:
                key = (tuple(step.levels[i] for i in data), step.before)
                after.setdefault(key, set()).add(step.after)
        return bool(data) and all(len(states) == 1 for states in after.values())

    def _taken(self, steps: Sequence[_Step], inputs: Sequence[int]) -> tuple[str, list[int]]:
        """What the state is after *steps*: ``(op, data)`` of the *inputs*."""
        told = [s for s in steps if s.after is not None]
        data = [
            i
            for i in inputs
            if any(
                self.after(s.changed, _flipped(s.levels, i), s.before) not in (None, s.after)
                for s in told
            )
        ]
        if len(data) == 1:
            if all(s.after == s.levels[data[0]] for s in told):
                return "copy", data
            if all(s.after != s.levels[data[0]] for s in told):
                return "invert", data
        return "logic", data


_EDGE_TO = ("negedge", "posedge")


def _flipped(levels: _Inputs, i: int) -> _Inputs:
    return (*levels[:i], 1 - levels[i], *levels[i + 1 :])
