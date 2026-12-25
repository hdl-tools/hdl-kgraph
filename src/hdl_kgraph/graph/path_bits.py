"""A ``set_false_path`` on some bits of a vector (#692).

``set_false_path -through [get_nets {w[0]}]`` binds the net ``w``, as the graph has one
node for all its bits. :class:`ObjectBits` reads from the object which bits it names.
A crossing is then judged for each way that a bit takes from the launching to the
capturing register (:class:`PathBits`), and is waived when every way is, by one command
or by several.

**A way that is not certain is not waived.** Where the bits of the object are not known
(a net whose dimensions are not known, a bit of a black box's pin), or those that a
process reads, the command is undecided for the crossing, which stays listed. An object
that names only bits outside the range of the net names no net.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Collection, Hashable, Iterable, Mapping
from itertools import pairwise, product
from math import prod
from typing import TYPE_CHECKING, NamedTuple

from hdl_kgraph.graph import clocks
from hdl_kgraph.graph.name_globs import IndexBox, glob_bits
from hdl_kgraph.graph.selects import range_bounds, split_select
from hdl_kgraph.graph.tie_bits import named_select

if TYPE_CHECKING:
    from hdl_kgraph.graph.bit_reach import BitReach, Part
    from hdl_kgraph.graph.shapes import Shapes

#: A range of places in each dimension of a net, counted from its right end.
Box = tuple[tuple[int, int], ...]
#: Bits that no object tells apart: the net whose places they are (``""`` where all names
#: of the net have the same) and the box; ``None`` when they are not known.
Cell = tuple[str, Box] | None
#: ``(alias root, cell)``.
Spot = tuple[str, Cell]

#: What stands for a net that no object names in part.
WHOLE: Cell = ("", ())
#: Nets cut into more pieces are not told apart, nor are more ways than that looked at.
_MAX_CELLS = 1024
_MAX_PATHS = 4096
_WHOLE_RE = re.compile(r"(?:\[\*\])*")
#: What may be a select in a constraint.
_SELECT_RE = re.compile(r"\[|_\d+_")


class Named(NamedTuple):
    """The *boxes* of the net *net* that an object names; ``None``: not known."""

    net: str
    boxes: tuple[Box, ...] | None


#: ``(role, pattern)`` of an object.
Object = tuple[str, str]
#: The bits that each object on some bits of a net names, by alias root.
Parts = Mapping[Object, Mapping[str, tuple[Named, ...]]]


class Path(NamedTuple):
    """One way from the launching to the capturing registers of a crossing: the bits of
    the net *at* the crossing, those that the *launch* writes and the *capture* writes,
    and the nets *passed*. ``None``: not known. *complete* is false when nothing is
    known of the way before the crossing's net."""

    at: Spot
    launch: Spot | None
    capture: Spot | None
    passed: frozenset[Spot]
    complete: bool = True


def named_bits(query: str, pattern: str, net: str, shapes: Callable[[], Shapes]) -> Named | bool:
    """The bits of the net *net* that the object *pattern* names: ``True`` for all,
    ``False`` for none, as every index is out of range."""
    if (fit := glob_bits(query, pattern, net, shapes)) is not None:
        return True if fit.whole else _named_places(net, fit.boxes, shapes)
    if not _SELECT_RE.search(pattern):
        return True
    select = named_select(query, pattern, shapes().net_name(net))
    if select is not None and _WHOLE_RE.fullmatch(select):
        return True
    dims, parts = shapes().dimensions(net), split_select(select or "")
    if dims is None or not parts:
        return Named(net, None)
    box: list[tuple[int, int]] = []
    every = True
    dims = dims or [(0, 0)]  # a net of one bit
    if len(parts) > len(dims):
        return Named(net, None)
    for n, (left, right) in enumerate(dims):
        if left is None or right is None:
            return Named(net, None)
        low, high = sorted((left, right))
        first, op, last = range_bounds(parts[n]) if n < len(parts) else ("*", "", "")
        if first != "*":
            a, b = sorted((int(first), int(last) if op else int(first)))
            every = every and a <= low and high <= b
            low, high = max(low, a), min(high, b)
            if low > high:
                return False
        ends = sorted((abs(low - right), abs(high - right)))
        box.append((ends[0], ends[1]))
    return every or Named(net, (tuple(box),))


def _named_places(
    net: str, boxes: tuple[IndexBox, ...] | None, shapes: Callable[[], Shapes]
) -> Named | bool:
    """The bits *boxes* of the net *net* that a glob fits (#705); ``False`` for none."""
    dims = shapes().dimensions(net)
    if boxes is None or dims is None:
        return Named(net, None)
    out: list[Box] = []
    for box in boxes:
        ends = [
            sorted((abs(low - (right or 0)), abs(high - (right or 0))))
            for (low, high), (_left, right) in zip(box, dims, strict=True)
        ]
        out.append(tuple((low, high) for low, high in ends))
    return bool(out) and Named(net, tuple(sorted(out)))


class ObjectBits:
    """The objects of one ``set_false_path`` that name some bits of a net. Shared by
    both builders."""

    def __init__(self, shapes: Callable[[], Shapes]) -> None:
        self._shapes = shapes
        self._some: dict[Object, dict[str, set[Named]]] = {}
        self._all: dict[Object, set[str]] = defaultdict(set)

    def take(self, obj: Object, net: str, query: str, roots: frozenset[str]) -> frozenset[str]:
        """Note the bits that the object *obj* names of *net*, whose copies are *roots*;
        returns these, or none when it names no bit of the net."""
        found = named_bits(query, obj[1], net, self._shapes)
        if found is False:
            return frozenset()
        if found is True:
            self._all[obj] |= roots
        else:
            held = self._some.setdefault(obj, defaultdict(set))
            for root in roots:
                held[root].add(found)
        return roots

    def parts(self, counts_as: Callable[[Object], Hashable]) -> Parts:
        """The objects, without the nets that they name as a whole after all: each by
        itself, or together with others of its option that count alike."""
        groups: dict[Hashable, list[Object]] = defaultdict(list)
        for obj in sorted(self._some):
            groups[obj[0], counts_as(obj)].append(obj)
        out: dict[Object, dict[str, tuple[Named, ...]]] = {}
        for objs in groups.values():
            every: dict[str, set[Named]] = defaultdict(set)
            for obj in objs:
                for root, named in self._some[obj].items():
                    every[root] |= named
            whole = {root for root, named in every.items() if self._is_all(named)}
            for obj in objs:
                left = sorted(self._some[obj].keys() - whole - self._all[obj])
                if left:
                    out[obj] = {r: tuple(sorted(self._some[obj][r], key=repr)) for r in left}
        return out

    def _is_all(self, named: Iterable[Named]) -> bool:
        """Whether the objects *named* name every bit of a net together."""
        boxes: dict[str, set[Box]] = defaultdict(set)
        for each in named:
            boxes[each.net].update(each.boxes or ())
        for net, held in sorted(boxes.items()):
            sizes = [self._shapes().size(dim) for dim in self._shapes().dimensions(net) or ()]
            full = tuple((0, size - 1) for size in sizes if size is not None)
            if held and full and len(full) == len(sizes):
                cells = _cut(full, held)
                if cells and all(any(_within(cell, box) for box in held) for cell in cells):
                    return True
        return False


def _within(box: Box, other: Box) -> bool:
    return all(c <= a and b <= d for (a, b), (c, d) in zip(box, other, strict=True))


def _cut(box: Box, by: Iterable[Box]) -> list[Box]:
    """*box* in pieces, each inside or outside of every box of *by*; none when these
    are too many."""
    edges = [{low, high + 1} for low, high in box]
    for other in by:
        if len(other) != len(box):
            return []
        for cuts, (low, high), (a, b) in zip(edges, box, other, strict=True):
            cuts.update(at for at in (a, b + 1) if low < at <= high)
    if prod(len(cuts) - 1 for cuts in edges) > _MAX_CELLS:
        return []
    each = [[(a, b - 1) for a, b in pairwise(sorted(cuts))] for cuts in edges]
    return list(product(*each))


def bits_state(
    spot: Spot | None, roots: Collection[str], named: Mapping[str, tuple[Named, ...]]
) -> int:
    """Whether the bits *spot* are among those an object on the nets *roots* names: of
    those in *named*, the bits there, of the others all. One of
    :data:`~hdl_kgraph.graph.clocks.MATCH`, ``UNDECIDED`` and ``NO_MATCH``."""
    if spot is None:
        return clocks.UNDECIDED
    root, cell = spot
    if root not in roots:
        return clocks.NO_MATCH
    if root not in named:
        return clocks.MATCH
    state = clocks.NO_MATCH
    for each in named[root]:
        if cell is None or each.boxes is None or cell[0] not in ("", each.net):
            state = clocks.UNDECIDED
        elif any(_within(cell[1], box) for box in each.boxes):
            return clocks.MATCH
    return state


class PathBits:
    """The ways of the crossings, told apart by the bits that the false paths name.
    *reach* knows the bits that each process reads and writes; without it, no way is
    known. *tracked* are the nets of the objects, *named* the bits of them."""

    def __init__(
        self,
        reach: BitReach | None,
        named: Mapping[str, Iterable[Named]],
        tracked: Collection[str],
    ) -> None:
        self._reach = reach
        self._named = {root: sorted(set(each), key=repr) for root, each in named.items()}
        self._tracked = tracked
        self._found: dict[tuple[str, str, frozenset[str]], list[Path]] = {}

    def paths(self, ends: clocks.CrossingEnds) -> list[Path]:
        """Every way of the crossing with *ends*, at least one."""
        key = (ends.net, ends.launcher, ends.capturers)
        if key not in self._found:
            self._found[key] = self._ways(ends)
        return self._found[key]

    def _ways(self, ends: clocks.CrossingEnds) -> list[Path]:
        reach = self._reach
        readers = sorted(ends.capturers)
        spots: set[Spot] = set()
        if reach is not None:
            found = reach.paths(
                ends.launcher, ends.net, readers, self._split, self._tracked, _MAX_PATHS
            )
            if found:
                return sorted(found, key=repr)
            for proc in readers:
                for part in reach.demands(proc, ends.net):
                    spots.update((ends.net, cell) for _part, cell in self._split(ends.net, part))
        near = ends.net in ends.launch_nets
        return [
            Path(spot, spot if near else None, None, frozenset({spot}), False)
            for spot in sorted(spots, key=repr) or [(ends.net, None)]
        ]

    def _split(self, root: str, part: Part) -> list[tuple[Part, Cell]]:
        """The bits *part* of the net *root* in pieces that the objects tell apart."""
        named = self._named.get(root)
        if not named:
            return [(part, WHOLE)]
        reach = self._reach
        found = None if reach is None else reach.box(part)
        if reach is None or found is None:
            return [(part, None)]
        net = "" if reach.is_even(root) else clocks.base_id(part[0])
        boxes = [box for each in named if net in ("", each.net) for box in each.boxes or ()]
        pieces = _cut(found, boxes)
        return [(reach.part(part, box), (net, box)) for box in pieces] or [(part, None)]
