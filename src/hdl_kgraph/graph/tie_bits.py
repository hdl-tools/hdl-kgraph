"""A ``set_case_analysis`` on some bits of a vector (#693).

``set_case_analysis 0 [get_nets {s[3]}]`` binds the net ``s``, as the graph has one
node for all its bits. :func:`tie_bits` reads from the object which bits it names.
When all bits of the net are tied, by one command or by several, the net is tied.
Else its other bits still launch, and only two things follow
(:func:`constant_reads`):

* a process or connection without a clock that reads no other bit reads a constant;
* a condition on the whole vector (``s ? a : b``) is true as soon as one bit is 1.
  It is false only when every bit is 0.

**A tie whose bits are not certain decides nothing**: an index out of range, a net
whose dimensions are not known, a select with fewer indexes than the net has
dimensions, a bit of a black box's pin. The crossings then stay listed.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from itertools import product
from math import prod
from typing import TYPE_CHECKING

from hdl_kgraph.graph import clocks
from hdl_kgraph.graph.name_globs import IndexBox, glob_bits
from hdl_kgraph.graph.selects import range_bounds, split_select

if TYPE_CHECKING:
    from hdl_kgraph.graph.bit_reach import BitReach, Part
    from hdl_kgraph.graph.shapes import Shapes
    from hdl_kgraph.graph.ties import Naming, TiedNets

#: The indexes of one bit, one per dimension of its net.
Bit = tuple[int, ...]

#: Nets of more bits, and reads of more, are not looked at bit by bit.
_MAX_BITS = 4096
_WHOLE_RE = re.compile(r"(?:\[\*\])*")
#: What may be a select in a constraint.
_SELECT_RE = re.compile(r"[\[?*]|_\d+_")
_DC_BIT_RE = re.compile(r"_(\d+)_")
#: What names a register's bits: the select, or Design Compiler's, behind ``_reg``. Any
#: character that a name cannot have may be the separator behind it (#373).
_REGISTER_BITS_RE = re.compile(
    r"_[Rr][Ee][Gg](?:(?P<dc>(?:_\d+_)+)|(?P<select>(?:\[\s*(?:\d+|\*)\s*\])*))(?![\w$\[])"
)
_DC_NET_RE = re.compile(r"(?:_\d+_)+$")
#: Objects whose select is one of a cell's pin, not of the net bound to it.
_PIN_QUERIES = frozenset({clocks.BLACK_BOX_QUERY, clocks.BLACK_BOX_CELL_QUERY})


@dataclass(frozen=True)
class TiedBits:
    """The tied *bits* of the net *net*, each with its value (``""``: unknown).
    *inside*: they are known to be bits of the net. *reads*, for a pin, are the nets
    behind it, as read there, for which alone the tie holds. *whole*: these are all
    its bits, not all of one value."""

    net: str
    bits: Mapping[Bit, str]
    inside: bool
    whole: bool = False
    reads: frozenset[str] | None = None

    def holds(self, sig: str) -> bool:
        return self.reads is None or sig in self.reads


def named_select(query: str, pattern: str, name: str) -> str | None:
    """The select by which the SDC object *pattern* names bits of the net *name*:
    ``[3]``, ``[1][2]``, ``[*]``, also for Design Compiler's ``s_reg_3_``; ``""`` for
    the whole net, ``None`` when it is not known."""
    leaf = clocks.split_sdc_path(pattern)[-1]
    if query in clocks.REGISTER_QUERIES:
        cells = list(_REGISTER_BITS_RE.finditer(pattern))
        if not cells:
            return None
        cell = cells[-1]
        return _dc_select(cell["dc"]) if cell["dc"] else "".join(cell["select"].split())
    if leaf.lstrip("\\").strip() == name.lstrip("\\").strip():
        return ""  # ``\bus[3]`` is a name
    select = _select_behind(leaf)
    if not select and (bits := _DC_NET_RE.search(leaf)) and not name.endswith(bits[0]):
        select = _dc_select(bits[0])
    some = _WHOLE_RE.fullmatch(select) is None
    return None if some and query in _PIN_QUERIES else select


def _select_behind(name: str) -> str:
    return "".join(name[len(clocks.drop_bit_select(name)) :].split())


def _dc_select(bits: str) -> str:
    """The select of Design Compiler's bits: ``_3__2_`` -> ``[3][2]``."""
    return "".join(f"[{bit}]" for bit in _DC_BIT_RE.findall(bits))


def tie_bits(
    tied: dict[str, str],
    named: Mapping[str, Iterable[Naming]],
    values: Mapping[str, str],
    shapes: Callable[[], Shapes],
    unread: set[tuple[str, str]] | None = None,
) -> dict[str, TiedBits]:
    """The nets of *tied* (net -> value) that the constraints tie bit by bit, without
    those tied as a whole after all: when every bit has one value, it goes to *tied*.
    *named* says how the constraints name each net, *values* is constraint id ->
    value. *unread* collects the ``(constraint id, pattern)`` of the objects of which no
    bit is certain. Shared by both builders."""
    out: dict[str, TiedBits] = {}
    certain: set[tuple[str, str]] = set()
    unsure: set[tuple[str, str]] = set()
    for net in sorted(tied):
        namings = sorted(named.get(net, ()))
        if not any(_SELECT_RE.search(pattern) for _tc, _query, pattern, _via in namings):
            continue
        base = clocks.base_id(net)
        name, dims = shapes().net_name(base), shapes().dimensions(base)
        bits: dict[Bit, str] = {}
        for tc, query, pattern, _via in namings:
            if (fit := glob_bits(query, pattern, base, shapes)) is not None:  # #705
                every, found = fit.whole, _bits_in(fit.boxes)
            else:
                select = named_select(query, pattern, name)
                every = select is not None and _WHOLE_RE.fullmatch(select) is not None
                found = [] if every else _named_bits(select, dims)
            if every:
                certain.add((tc, pattern))
                break
            (certain if found else unsure).add((tc, pattern))
            for bit in found:
                bits[bit] = values[tc] if bits.get(bit, values[tc]) == values[tc] else ""
        else:
            sizes = [shapes().size(dim) for dim in dims or ()]
            inside = dims is not None and None not in sizes
            whole = inside and len(bits) == prod(size or 0 for size in sizes)
            tied[net] = ""
            if whole and len(each := set(bits.values())) == 1:
                tied[net] = each.pop()
            else:
                out[net] = TiedBits(net, bits, inside, whole)
    if unread is not None:
        unread |= unsure - certain
    return out


def _bits_in(boxes: Iterable[IndexBox] | None) -> list[Bit]:
    """The bits in *boxes*; none when they are not known or too many."""
    out: list[Bit] = []
    for box in boxes or ():
        ranges = [range(low, high + 1) for low, high in box]
        if len(out) + prod(map(len, ranges)) > _MAX_BITS:
            return []
        out += product(*ranges)
    return out


def _named_bits(select: str | None, dims: list[tuple[int | None, int | None]] | None) -> list[Bit]:
    """The bits *select* names of a net with the dimensions *dims*; none when that is
    not certain."""
    parts = split_select(select or "")
    if parts is None or dims is None:
        return []
    if not dims:
        return [()] if parts == ["[0]"] else []  # of a net of one bit
    if len(parts) != len(dims):
        return []
    ranges: list[range] = []
    for part, (left, right) in zip(parts, dims, strict=True):
        a, op, b = range_bounds(part)
        if a == "*":
            if left is None or right is None:
                return []
            low, high = min(left, right), max(left, right)
        else:
            low, high = sorted((int(a), int(b) if op else int(a)))
            if left is not None and right is not None:
                inside = min(left, right) <= low and high <= max(left, right)
                if not inside:
                    return []
        ranges.append(range(low, high + 1))
    if prod(map(len, ranges)) > _MAX_BITS:
        return []
    return list(product(*ranges))


def constant_reads(
    tied: TiedNets,
    reach: BitReach | None,
    readers: Mapping[str, Iterable[str]],
    drivers: Mapping[str, Collection[str]],
) -> tuple[dict[str, set[str]], dict[str, str]]:
    """Process -> the net roots of which it reads tied bits only; and the nets, as
    read, that a tied bit makes true as a condition -> ``"1"``. *readers* and *drivers*
    are those of each root. *reach* tells the bits a process reads; without it nothing
    is known."""
    constant: dict[str, set[str]] = defaultdict(set)
    true: dict[str, str] = {}
    if reach is None:
        return {}, {}
    for root, parts in sorted(_through_ports(tied, reach, readers, drivers).items()):
        for proc in readers.get(root, ()):
            demands = reach.demands(proc, root)
            if demands and all(_is_tied(root, part, parts, reach) for part in demands):
                constant[proc].add(root)
            for sig in {sig for sig, _steps in demands} - true.keys():
                if any(
                    part.inside
                    and part.holds(sig)
                    and "1" in part.bits.values()
                    and (clocks.base_id(sig) == clocks.base_id(part.net) or reach.is_even(root))
                    for part in parts
                ):
                    true[sig] = "1"
    return dict(constant), true


def _through_ports(
    tied: TiedNets,
    reach: BitReach,
    readers: Mapping[str, Iterable[str]],
    drivers: Mapping[str, Collection[str]],
) -> dict[str, list[TiedBits]]:
    """The tied bits of *tied*, with those of the ports that are connected to a part of
    such a net (``.i(s[3:2])``) and to nothing else. These have no value."""
    out = {root: list(parts) for root, parts in tied.bits.items()}
    todo = sorted(out)
    while todo:
        root = todo.pop()
        for proc in sorted(readers.get(root, ())):
            port = reach.port_on_part(proc)
            if port is None or set(drivers.get(port.root, ())) != {proc}:
                continue
            bits = {
                bit: ""
                for bit, wants in port.bits.items()
                if all(_is_tied(root, want, out[root], reach) for want in wants)
            }
            if bits and all(tie.net != port.net for tie in out.get(port.root, ())):
                whole = len(bits) == len(port.bits)
                out.setdefault(port.root, []).append(TiedBits(port.net, bits, True, whole))
                todo.append(port.root)
    return out


def _is_tied(root: str, part: Part, ties: Iterable[TiedBits], reach: BitReach) -> bool:
    """Whether every bit of *part*, of the net *root*, is tied."""
    sig, steps = part
    if not steps or any(member for member, _low, _high in steps):
        return False
    ranges = [range(low, high + 1) for _member, low, high in steps]
    if prod(map(len, ranges)) > _MAX_BITS:
        return False
    left = set(product(*ranges))
    for tie in ties:
        if not tie.holds(sig):
            continue
        if clocks.base_id(sig) == clocks.base_id(tie.net):
            left -= tie.bits.keys()
        elif reach.is_even(root):
            places = {reach.place(tie.net, bit) for bit in tie.bits} - {None}
            left = {bit for bit in left if reach.place(sig, bit) not in places}
    return not left
