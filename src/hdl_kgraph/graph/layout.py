"""How the bits of a type lie side by side (#664, #765): of ``logic [1:0][7:0]`` and of a
``struct`` whose members have known widths."""

from __future__ import annotations

from collections.abc import Sequence
from math import prod
from typing import NamedTuple

#: One step of a select: a member ``(name, 0, 0)`` or an index range ``("", low, high)``.
Step = tuple[str, int, int]
#: The longest part of a select whose value is known; ``()`` is the whole net.
Steps = tuple[Step, ...]


def indexes(dim: tuple[int, int], low: int, high: int) -> Steps:
    """The step for the places *low* to *high*, from the right end, of a dimension."""
    left, right = dim
    if left >= right:
        return (("", right + low, right + high),)
    return (("", right - high, right - low),)


class Layout(NamedTuple):
    """The dimensions of a type, ``(left, right)``, and the members of the ``struct`` that
    they multiply, the one with the lowest bits first."""

    dims: tuple[tuple[int, int], ...]
    fields: tuple[tuple[str, Layout], ...] | None = None

    @property
    def width(self) -> int:
        one = 1 if self.fields is None else sum(held.width for _name, held in self.fields)
        return prod(abs(left - right) + 1 for left, right in self.dims) * one

    def span(self, steps: Sequence[Step]) -> tuple[int, int] | None:
        """The bits that *steps* select, counted from the right; ``None`` when they are not
        known or do not lie side by side."""
        rest = list(steps)
        low = high = 0
        for left, right in self.dims:
            size = abs(left - right) + 1
            member, a, b = rest.pop(0) if rest else ("", left, right)
            if member or min(a, b) < min(left, right) or max(a, b) > max(left, right):
                return None
            first, last = sorted((abs(a - right), abs(b - right)))
            if high > low and last - first + 1 != size:
                return None
            low, high = low * size + first, high * size + last
        if self.fields is None:
            return None if rest else (low, high)
        one = Layout((), self.fields).width
        if not rest:
            return low * one, high * one + one - 1
        place = low * one
        for name, held in self.fields if low == high else ():
            if name == rest[0][0]:
                inner = held.span(rest[1:])
                return None if inner is None else (place + inner[0], place + inner[1])
            place += held.width
        return None

    def parts(self, low: int, high: int) -> list[Steps]:
        """The selects that are together the bits *low* to *high* (:meth:`span`)."""
        if low == 0 and high + 1 == self.width:
            return [()]
        out: list[Steps] = []
        if not self.dims:
            place = 0
            for name, held in self.fields or ():
                a, b = max(low, place), min(high, place + held.width - 1)
                if a <= b:
                    member: Step = (name, 0, 0)
                    out += [(member, *rest) for rest in held.parts(a - place, b - place)]
                place += held.width
            return out
        inner = Layout(self.dims[1:], self.fields)
        each = inner.width
        first, last = low // each, high // each
        if first == last:
            step = indexes(self.dims[0], first, first)
            return [step + rest for rest in inner.parts(low % each, high % each)]
        if low % each:
            out += self.parts(low, (first + 1) * each - 1)
            first += 1
        if (high + 1) % each:
            out += self.parts(last * each, high)
            last -= 1
        return out if first > last else [*out, indexes(self.dims[0], first, last)]
