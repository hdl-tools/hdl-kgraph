"""Registers that load their own value back (#621).

``else q <= q;`` says that ``q`` keeps its value, as leaving the ``else`` out
does, and so does ``else q <= n;`` with ``assign n = q;``. Such a loop is no
second register behind the first. ``s <= {s[0], d};`` is one: there a bit of
``s`` loads another bit of it. The transfer facts name whole nets, so this
module compares the bits of each copy of a design unit: a loop of copies that
move no bit to another place only holds.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass, field

from hdl_kgraph.schema import Node

_LANE_RE = re.compile(r"([A-Za-z_][\w$]*)((?:\.[A-Za-z_][\w$]*|\[[^\[\]]*\])*)")
_LITERAL_RE = re.compile(r"(\d+)?'[sS]?[bodhBODH][\w?]+|'[01xzXZ]|\d+")
_NAME_RE = re.compile(r"(?<![\w$'.])[A-Za-z_][\w$]*")
_BIT_RE = re.compile(r"\[(\d+)\]")
_RANGE_RE = re.compile(r"\[(\d+):(\d+)\]")
_SCALAR_RE = re.compile(r"(?:input|output|inout|logic|reg|bit|wire|var|signed|unsigned|\s)*")

#: A name with its select, blanks removed (``("s", "[0]")``); a literal has no name.
_Lane = tuple[str, str]
#: Name -> its lowest bit and its number of bits, where they are known.
Ranges = Mapping[str, tuple[int, int] | None]
#: The same for each net of a unit: its name and the numbers of the generate
#: blocks it is declared in (``attrs["blocks"]``, #476).
Declared = Mapping[tuple[str, tuple[int, ...]], tuple[int, int] | None]


def declared_range(type_text: str, unpacked_dims: str) -> tuple[int, int] | None:
    """The lowest bit and the width of a declared ``logic [h:l]`` or scalar."""
    if unpacked_dims:
        return None
    text = "".join(type_text.split())
    dims = _RANGE_RE.search(text)
    if dims is None:
        return (0, 1) if _SCALAR_RE.fullmatch(type_text) else None
    low, high = int(dims[2]), int(dims[1])
    rest = text[: dims.start()] + text[dims.end() :]
    return (low, high - low + 1) if high >= low and _SCALAR_RE.fullmatch(rest) else None


def _inner(text: str) -> str | None:
    """What one pair of brackets around all of *text* holds."""
    if text[:1] not in ("(", "{"):
        return None
    depth = 0
    for at, char in enumerate(text):
        depth += (char in "({[") - (char in ")}]")
        if depth == 0:
            return text[1:-1] if at == len(text) - 1 else None
    return None


def _lanes(text: str) -> list[_Lane] | None:
    """The names and literals *text* puts side by side, first the highest;
    ``None`` when it is no name, literal or concatenation of them."""
    while (inner := _inner(text)) is not None:
        text = inner
    parts: list[str] = []
    depth = start = 0
    for at, char in enumerate(text):
        depth += (char in "({[") - (char in ")}]")
        if char == "," and depth == 0:
            parts.append(text[start:at])
            start = at + 1
    parts.append(text[start:])
    if len(parts) > 1:
        out: list[_Lane] = []
        for part in parts:
            lanes = _lanes(part)
            if lanes is None:
                return None
            out.extend(lanes)
        return out
    if match := _LANE_RE.fullmatch(text):
        return [(match[1], match[2])]
    return [("", text)] if _LITERAL_RE.fullmatch(text) else None


def _bits(lane: _Lane, ranges: Ranges) -> tuple[int, int] | None:
    """The lowest bit and the width of *lane*, where they are known."""
    name, select = lane
    if not name:
        literal = _LITERAL_RE.fullmatch(select)
        return (0, int(literal[1])) if literal and literal[1] else None
    if not select:
        return ranges.get(name)
    if bit := _BIT_RE.fullmatch(select):
        return int(bit[1]), 1
    if (part := _RANGE_RE.fullmatch(select)) and int(part[1]) >= int(part[2]):
        return int(part[2]), int(part[1]) - int(part[2]) + 1
    return None


def _placed(lanes: list[_Lane], ranges: Ranges) -> Iterator[tuple[str, int, int, int]] | None:
    """``(name, low bit, position, width)`` of each lane, from the right."""
    out: list[tuple[str, int, int, int]] = []
    at = 0
    for lane in reversed(lanes):
        bits = _bits(lane, ranges)
        if bits is None:
            return None
        out.append((lane[0], bits[0], at, bits[1]))
        at += bits[1]
    return iter(out)


def _copies(lhs: str, rhs: str, ranges: Ranges) -> dict[tuple[str, str], bool]:
    """``(target, source)`` -> whether each bit of *source* that *lhs* loads
    from *rhs* keeps its place. What is not certain does not."""
    lhs, rhs = "".join(lhs.split()), "".join(rhs.split())
    to, source = _lanes(lhs), _lanes(rhs)
    if to is None or source is None:
        return {(t, s): False for t in _NAME_RE.findall(lhs) for s in _NAME_RE.findall(rhs)}
    out: dict[tuple[str, str], bool] = {}

    def note(target: str, name: str, keeps: bool) -> None:
        if target and name:
            out[target, name] = keeps and out.get((target, name), True)

    if [select for _name, select in to] == [select for _name, select in source] and (
        len(to) == 1 or to == source
    ):
        for (target, _), (name, _) in zip(to, source, strict=True):
            note(target, name, True)
        return out
    places, sources = _placed(to, ranges), _placed(source, ranges)
    if places is None or sources is None:
        for target, _ in to:
            for name, _ in source:
                note(target, name, False)
        return out
    held = list(sources)
    for target, to_low, to_at, to_width in places:
        for name, low, at, width in held:
            if at < to_at + to_width and to_at < at + width:
                note(target, name, to_low - to_at == low - at)
    return out


def _closure(start: Collection[str], onward: Mapping[str, set[str]]) -> set[str]:
    reached, todo = set(start), list(start)
    while todo:
        new = onward.get(todo.pop(), set()) - reached
        reached |= new
        todo.extend(new)
    return reached


@dataclass
class _Process:
    node: Node
    clocked: bool
    locals_: frozenset[str]
    copies: list[tuple[str, str]] = field(default_factory=list)
    #: Copies whose bits are not known: of a task's arguments.
    unknown: set[tuple[str, str]] = field(default_factory=set)
    #: What a task loads from an expression that is no copy.
    logic: set[tuple[str, str]] = field(default_factory=set)

    def task_copy(self, lhs: str, rhs: str, rename: Mapping[str, str]) -> None:
        """A copy in an inlined task, whose argument *rename* maps to a net:
        it stands for the net or a part of it."""
        lanes = _lanes("".join(rhs.split()))
        names = _NAME_RE.findall(rhs) if lanes is None else [name for name, _ in lanes if name]
        (self.logic if lanes is None else self.unknown).update(
            (rename.get(target, target), rename.get(name, name))
            for target in _NAME_RE.findall(lhs)
            for name in names
        )


class UnitCopies:
    """The plain copies of one design unit, process by process."""

    def __init__(self) -> None:
        self._processes: list[_Process] = []

    def process(self, node: Node, clocked: bool, locals_: Collection[str]) -> _Process:
        process = _Process(node, clocked, frozenset(locals_))
        self._processes.append(process)
        return process

    def record(self, declared: Declared) -> None:
        """Set ``attrs["holds"]`` of each clocked process: ``[register, source]``
        where *source*, the register itself or a net without a register on the
        way, only brings the register's own bits back to their places."""
        scopes: dict[str, set[tuple[int, ...]]] = defaultdict(set)
        for name, blocks in declared:
            scopes[name].add(blocks)
        ranges = {name: bits for (name, _blocks), bits in declared.items()}
        several = {name for name, blocks in scopes.items() if len(blocks) > 1}

        def nets(process: _Process) -> dict[str, str]:
            """Name -> the net it is in *process*, for the names that several
            scopes declare (#476): the innermost one, told by its blocks."""
            here = tuple(process.node.attrs.get("blocks") or ())
            found: dict[str, str] = {}
            for name in several - process.locals_:
                seen = [blocks for blocks in scopes[name] if blocks == here[: len(blocks)]]
                found[name] = f"{name} {max(seen, key=len)}" if seen else f"{name} ?"
            return found

        comb: dict[tuple[str, str], bool] = {}
        clocked: list[tuple[_Process, dict[tuple[str, str], bool]]] = []
        for process in self._processes:
            # A local hides the net of its name.
            known = {n: r for n, r in ranges.items() if n not in process.locals_}
            net = nets(process) if several else {}
            for name in net:
                at = max((b for b in scopes[name] if net[name] == f"{name} {b}"), default=None)
                known[name] = None if at is None else declared[name, at]
            # One bit has one place.
            pairs = {
                pair: known.get(pair[0]) == known.get(pair[1]) == (0, 1)
                for pair in sorted(process.unknown)
            }
            pairs.update(dict.fromkeys(process.logic, False))
            for lhs, rhs in process.copies:
                for pair, keeps in _copies(lhs, rhs, known).items():
                    pairs[pair] = keeps and pairs.get(pair, True)
            if net:
                pairs = {(net.get(t, t), net.get(s, s)): keeps for (t, s), keeps in pairs.items()}
            if process.clocked:
                clocked.append((process, pairs))
                continue
            for (target, source), keeps in pairs.items():
                if target not in process.locals_ and source not in process.locals_:
                    comb[target, source] = keeps and comb.get((target, source), True)
        for process, pairs in clocked:
            net = nets(process) if several else {}
            blocking = process.node.attrs.get("blocking") or ()
            passes = {net.get(name, name) for name in blocking} | process.locals_
            through = dict(comb)
            for pair, keeps in pairs.items():
                if pair[0] in passes:
                    through[pair] = keeps and through.get(pair, True)
            fed: dict[str, set[str]] = defaultdict(set)
            feeds: dict[str, set[str]] = defaultdict(set)
            for target, source in through:
                fed[source].add(target)
                feeds[target].add(source)
            holds: set[tuple[str, str]] = set()
            for register in sorted({target for target, _ in pairs} - passes):
                loads = {source for target, source in pairs if target == register}
                loop = _closure({register}, fed) & _closure(loads, feeds) | {register}
                back = loads & loop
                if back and all(
                    keeps
                    for (target, source), keeps in [
                        *through.items(),
                        *((p, k) for p, k in pairs.items() if p[0] == register),
                    ]
                    if source in loop and target in loop
                ):
                    # A blocking value is resolved in the facts: they name the register.
                    holds.update((register, source) for source in {register, *back})
            if found := sorted(p for p in holds if p[1] not in process.locals_):
                process.node.attrs["holds"] = [[n.partition(" ")[0] for n in p] for p in found]
