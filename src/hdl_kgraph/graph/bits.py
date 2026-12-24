"""The bits of a vector of clocks as clocks of their own (#661).

The graph has one node per net, so ``ck[0]`` and ``ck[1]`` are one net and a domain
found from the net on a clock pin would hold both. Where the clock pins of a design
name parts of nets, :func:`clock_bits` finds out what each such bit is, and gives
the alias analysis (:func:`hdl_kgraph.graph.clocks.alias_view`) a net per bit.

It walks from the clock pins to their sources, bit by bit: from an input port to
what each instance connects to it, from a net to the output port that drives it, and
through each ``assign`` that copies (``ck[0] = ca``, ``ck = {cb, ca}``) or gates
(``gck[i] = clk & en[i]``) it. The iterations of a generate loop are told apart
where its range is known. **Two bits of one net are one clock only when both walks
end at one source** in every instance (:meth:`_Walk.same`); then the net stays as it
is. Else each of the bits is a net (:func:`bit_id`) of its own, a process in a loop
is one process per clock, and an instance in a loop is expanded per element.

This is the opposite of the rule for data: there a bit that is not understood may
come from every clock, here it may be a clock of its own. Only a clock pin on a bit
that is not known (``ck[sel]``) leaves the net one clock, and is reported
(:attr:`ClockBits.undecided`).
"""

from __future__ import annotations

import functools
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import product
from typing import Any, NamedTuple, Protocol

from hdl_kgraph.graph.const_expr import eval_const_int, eval_loop_range, split_array_dims
from hdl_kgraph.graph.elements import Decl, Declarations, Design
from hdl_kgraph.graph.selects import (
    UNKNOWN,
    NetExpr,
    bit_of,
    nets_in,
    range_bounds,
    read_net_expr,
    split_select,
    vhdl_select,
    width_of,
)
from hdl_kgraph.names import vhdl_name
from hdl_kgraph.schema import EdgeKind, Language, NodeKind

#: The id of a bit, or of a process for some iterations of its loop, is
#: ``BIT_MARK + node + BIT_SEP + label``. Above every real id and below every
#: per-instance copy, so an alias component is still named by a real net in it.
BIT_MARK = "\U0010fffe"
BIT_SEP = "\x1b"

#: What an ``assign`` says it copies or gates (``clocks.copies_of``,
#: ``clocks.gates_of``, #661).
COPY_ATTRS = ("net_aliases", "gate_terms", "part_copies")

#: Iterations or elements past which a loop is not expanded.
MAX_ITERATIONS = 64
#: Bits of one ``assign`` looked at.
_MAX_BITS = 1024
_MAX_STEPS = 256
#: Cap on the clock pins ``undecided_clock_bits`` names.
MAX_UNDECIDED = 5
_WORD_RE = re.compile(r"(?<![\w.$'])[A-Za-z_]\w*")
_VHDL_PART_RE = re.compile(r"\s*([A-Za-z]\w*)\s*([(.].*)", re.DOTALL)

#: The VHDL types of one bit.
_VHDL_BITS = frozenset({"std_logic", "std_ulogic", "bit"})

#: Which bit of a net: the iterations of the loops that declare it (``g=0``), then
#: the select as text with numbers (``[1]``, ``.a``), ``""`` for a net without one.
Key = tuple[tuple[str, ...], str]
WHOLE: Key = ((), "")
Env = Mapping[str, int]
#: A bit: ``(net id, key)``.
Bit = tuple[str, Key]


def bit_id(node: str, label: str) -> str:
    """The id of the bit, or the iterations, *label* of *node*."""
    return f"{BIT_MARK}{node}{BIT_SEP}{label}"


def split_bit_id(node: str) -> tuple[str, str]:
    """``(node, label)`` of a :func:`bit_id`; the label of any other id is ``""``."""
    if not node.startswith(BIT_MARK):
        return node, ""
    real, _sep, label = node[len(BIT_MARK) :].partition(BIT_SEP)
    return real, label


def whole_net(node: str) -> str:
    """*node* without the bit it stands for (not of a per-instance copy)."""
    return split_bit_id(node)[0]


def key_label(key: Key) -> str:
    """How *key* reads behind the net: ``[1]``, ``{g=0}[1]``."""
    loops, select = key
    return (f"{{{','.join(loops)}}}" if loops else "") + select


class PortRow(NamedTuple):
    """One net of the expression an instance connects to a port."""

    inst: str
    formal: str
    net: str
    name: str
    conf: float
    outward: bool
    expr: str


#: ``(kind, net id, net name, confidence)`` of the DRIVES and READS edges.
Refs = Sequence[tuple[EdgeKind, str, str, float]]


class BitFacts(Protocol):
    """What :func:`clock_bits` reads of the linked design."""

    @property
    def design(self) -> Design: ...

    def pinned(self) -> dict[str, dict[str, Any]]:
        """The attrs of the nodes whose ``parts`` tell what part clocks them."""

    def assigns(self) -> dict[str, tuple[dict[str, Any], Refs]]:
        """The attrs and refs of the processes with one of :data:`COPY_ATTRS`."""

    def ports(self) -> list[PortRow]:
        """Every port connection that carries data."""

    def attrs(self, nodes: Iterable[str]) -> dict[str, dict[str, Any]]:
        """The attrs of some nodes."""

    def names(self, nodes: Iterable[str]) -> dict[str, str]:
        """The names of some nodes."""


@dataclass
class ClockBits:
    """What :func:`clock_bits` found, for the alias analysis."""

    #: ``(clocked node, net)`` -> the ``(node or its iterations, net or bit)``.
    clocked: dict[tuple[str, str], list[tuple[str, str]]] = field(default_factory=dict)
    #: A node with several clocks by its loops -> each :func:`bit_id` of it.
    copies: dict[str, list[str]] = field(default_factory=dict)
    #: That id -> the iterations it stands for.
    iterations: dict[str, list[dict[str, int]]] = field(default_factory=dict)
    #: The connections of bits: ``(instance, element, formal, actual, confidence)``,
    #: the element as ``clocks.keyed_id`` has it (``[1]``), ``""`` for all of them.
    bindings: list[tuple[str, str, str, str, float]] = field(default_factory=list)
    #: The copies and gates of bits, as ``clocks.Copy`` and ``clocks.Gate``.
    assigns: list[tuple[str, str, str, float]] = field(default_factory=list)
    gates: list[tuple[str, str, tuple[str, ...], float]] = field(default_factory=list)
    #: The connections ``(instance, formal, actual)`` and copies ``(process, left,
    #: right)`` of whole nets that these stand for.
    replaced: set[tuple[str, str, str]] = field(default_factory=set)
    #: The same gates, of whole nets.
    net_gates: list[tuple[str, str, tuple[str, ...], float]] = field(default_factory=list)
    #: An instance to expand per element -> ``(index ranges, valid indexes)``.
    elements: dict[str, tuple[tuple[tuple[int, int], ...], tuple[tuple[int, ...], ...]]] = field(
        default_factory=dict
    )
    #: A net with bits that are clocks -> the select text of each -> its id.
    nets: dict[str, dict[str, str]] = field(default_factory=dict)
    #: ``(node, net name, select)`` of each clock pin on a bit that is not known:
    #: all of the net is one clock there. And ``(instance, "", expression)`` of
    #: each clock port whose elements are not known: they are one. And ``(net, "",
    #: terms)`` of the gates of which each term may be the clock.
    undecided: list[tuple[str, str, str]] = field(default_factory=list)
    #: The bits that get their value from a net that is one net with them.
    fed: set[str] = field(default_factory=set)

    @functools.cached_property
    def apart(self) -> list[str]:
        """The nets whose bits are several clocks."""
        return sorted(n for n, held in self.nets.items() if any(b != n for b in held.values()))

    def edge(self, src: str, dst: str, clock: bool) -> list[tuple[str, str]]:
        """An edge of the process *src* once per copy of it; a CLOCKED_BY edge
        (*clock*) to the bits that clock each."""
        held = self.clocked.get((src, dst)) if clock else None
        return [(copy, dst) for copy in self.copies.get(src, (src,))] if held is None else held

    def of(self, net: str, select: str) -> list[str]:
        """The ids of the bits *select* (``[1]``, ``""`` for all) of *net*."""
        held = self.nets.get(net)
        if held is None or net not in self.apart:
            return [net]
        if select in held:
            return [held[select]]
        steps = split_select(select) or []
        if not steps or any(not re.fullmatch(r"\[\d+\]", step) for step in steps):
            return sorted(set(held.values()))
        return [bit_id(net, select)]  # a bit no clock pin reads


class _Use(NamedTuple):
    """An expression on a port of an instance."""

    inst: str
    outward: bool
    expr: NetExpr
    text: str
    nets: dict[str, tuple[str, float]]  # name -> (id, confidence)


class _Assign(NamedTuple):
    proc: str
    lhs: NetExpr
    rhs: NetExpr
    drives: dict[str, tuple[str, float]]
    reads: dict[str, tuple[str, float]]
    loops: Mapping[str, Any]
    #: It may not be in the design: in a generate ``if`` or an `` `ifdef `` branch.
    maybe: bool
    #: That only conditions on the variables of its loops decide.
    only_loops: bool

    @property
    def whole(self) -> bool:
        """It copies one whole net to another."""
        return self.lhs[0] == self.rhs[0] == "net" and not self.lhs[2] and not self.rhs[2]


class _Source(NamedTuple):
    """What drives a bit: *kind* ``copy``, ``gate``, ``port`` or ``maybe``."""

    kind: str
    node: str  # the process or the instance
    env: tuple[tuple[str, int], ...]
    bits: tuple[Bit, ...]
    conf: float


def clock_bits(
    facts: BitFacts,
    clocked: Iterable[tuple[str, str]],
    pairs: Iterable[tuple[str, str]],
    parts: Iterable[tuple[str, str]],
    drives: Callable[[], Iterable[str]],
    has: Callable[[PortRow], bool] = lambda row: True,
) -> ClockBits | None:
    """The bits that are clocks (see the module), or ``None`` when every clock
    pin of the design takes a whole net.

    *clocked* are the CLOCKED_BY ``(node, net)`` edges, *pairs* the ``(port, net)``
    connections of whole nets, *parts* those of parts of nets and expressions,
    *drives* the nets some process drives. *has* tells whether the compile analysed
    has a connection (#639). Shared by the NetworkX and SQL paths."""
    clocked = sorted(set(clocked))
    pairs = list(pairs)
    pinned = facts.pinned()
    if not pinned:
        find = _groups(pairs)
        hot = {find(net) for _node, net in clocked}
        if not any(find(net) in hot for pair in parts for net in pair) and not any(
            attrs.get("part_copies")
            and any(kind is EdgeKind.DRIVES and find(net) in hot for kind, net, _n, _c in refs)
            for attrs, refs in facts.assigns().values()
        ):
            return None
    return _Walk(facts, clocked, pairs, pinned, drives, has).run()


def _groups(pairs: Iterable[tuple[str, str]]) -> Callable[[str], str]:
    parent: dict[str, str] = {}

    def find(net: str) -> str:
        parent.setdefault(net, net)
        while parent[net] != net:
            parent[net] = parent[parent[net]]
            net = parent[net]
        return net

    for a, b in pairs:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)
    return find


class _Walk:
    def __init__(
        self,
        facts: BitFacts,
        clocked: list[tuple[str, str]],
        pairs: list[tuple[str, str]],
        pinned: dict[str, dict[str, Any]],
        drives: Callable[[], Iterable[str]],
        has: Callable[[PortRow], bool],
    ) -> None:
        self._facts = facts
        self._clocked = clocked
        self._pinned = pinned
        self._names: dict[str, str] = {}
        self._decls = Declarations(facts.design, self._name)
        self._find = _groups(pairs)
        self._decl: dict[str, Decl | None] = {}
        self._dims: dict[str, list[tuple[int | None, int | None]] | None] = {}
        self._drives = drives
        self._driven: set[str] | None = None
        self._uses: dict[str, list[_Use]] = defaultdict(list)  # of a port
        self._ports: dict[str, list[tuple[str, _Use]]] = defaultdict(list)  # that drive a net
        self._read_ports(has)
        self._assigns: dict[str, list[_Assign]] = defaultdict(list)  # that drive a net
        self._read_assigns()
        self._inst_loops = facts.attrs({use.inst for uses in self._uses.values() for use in uses})
        self._found: dict[Bit, list[_Source]] = {}
        self._envs: dict[Any, list[dict[str, int]] | None] = {}
        self._hot: set[str] = set()  # whole nets
        self._clocks: set[Bit] = set()
        self._is_clock: dict[Bit, bool] = {}
        self._wanted: dict[str, set[Key]] = defaultdict(set)
        self._merged: set[str] = set()
        self._undecided: set[tuple[str, str, str]] = set()
        self._same: dict[frozenset[Any], bool] = {}

    # -- the design -------------------------------------------------------- #
    def _is_plain(
        self, left: NetExpr, right: NetExpr, drives: Mapping[str, tuple[str, float]]
    ) -> bool:
        """Whether a VHDL assignment copies or gates whole scalar nets: a net that
        one drives is a clock of its own, in every design (#216)."""
        if left[0] != "net" or any(select for _name, select in (*nets_in(left), *nets_in(right))):
            return False
        net = drives.get(left[1], ("",))[0]
        decl = self._declared(net)
        if decl is None or decl.language is not Language.VHDL:
            return False
        return self._dimensions(net) == []

    def _name(self, net: str) -> str:
        if net not in self._names:
            self._names.update(self._facts.names([net]))
        return self._names.get(net, net)

    def _read_ports(self, has: Callable[[PortRow], bool]) -> None:
        found: dict[tuple[str, str, bool, str], dict[str, tuple[str, float]]] = defaultdict(dict)
        for row in self._facts.ports():
            if has(row):
                self._names[row.net] = row.name
                found[row.inst, row.formal, row.outward, row.expr][row.name] = (row.net, row.conf)
        for (inst, formal, outward, text), nets in sorted(found.items()):
            use = _Use(inst, outward, _port_expr(text, nets), text, nets)
            if not outward:
                self._uses[formal].append(use)
            else:
                for net, _conf in nets.values():
                    self._ports[net].append((formal, use))
                self._uses.setdefault(formal, [])

    def _read_assigns(self) -> None:
        for proc, (attrs, refs) in sorted(self._facts.assigns().items()):
            ends: dict[EdgeKind, dict[str, tuple[str, float]]] = {
                EdgeKind.DRIVES: {},
                EdgeKind.READS: {},
            }
            several: set[tuple[EdgeKind, str]] = set()
            for kind, net, name, conf in refs:
                if name in ends[kind] and ends[kind][name][0] != net:
                    several.add((kind, name))
                ends[kind][name] = (net, conf)
                self._names[net] = name
            for kind, name in several:
                del ends[kind][name]
            loops: dict[str, Any] = attrs.get("loops") or {}
            maybe = bool(attrs.get("conditional") or attrs.get("cond_generate"))
            only_loops = bool(loops) and not (attrs.get("conditional") or loops.get("others"))
            exprs: list[tuple[NetExpr, NetExpr]] = [
                (("net", str(lhs), ""), ("net", str(rhs), ""))
                for lhs, rhs in attrs.get("net_aliases") or ()
            ]
            for lhs, terms in attrs.get("gate_terms") or ():
                gate = ("gate", tuple(("net", str(term), "") for term in terms))
                exprs.append((("net", str(lhs), ""), gate))
            for lhs, rhs in attrs.get("part_copies") or ():
                exprs.append((read_net_expr(lhs), read_net_expr(rhs)))
            for left, right in exprs:
                if self._is_plain(left, right, ends[EdgeKind.DRIVES]):
                    continue
                made = _Assign(
                    proc,
                    left,
                    right,
                    ends[EdgeKind.DRIVES],
                    ends[EdgeKind.READS],
                    loops,
                    maybe,
                    only_loops,
                )
                for name in {name for name, _select in nets_in(left)}:
                    if held := made.drives.get(name):
                        self._assigns[held[0]].append(made)

    def _declared(self, net: str) -> Decl | None:
        if net not in self._decl:
            decls = [d for d in self._decls.lookup(self._name(net)) if d.id == net]
            self._decl[net] = decls[0] if len(decls) == 1 else None
        return self._decl[net]

    def _is_input(self, net: str) -> bool:
        decl = self._declared(net)
        return decl is not None and decl.kind is NodeKind.PORT

    def _value(self, net: str, text: str, env: Env) -> int | None:
        """The value of an index of *net*, an expression of its unit, when it is
        the same in every instance."""
        found = self._values(net, text, env)
        return next(iter(found)) if found is not None and len(found) == 1 else None

    def _values(self, net: str, text: str, env: Env) -> frozenset[int] | None:
        """The values *text* has in the instances of the unit of *net*."""

        def number(word: re.Match[str]) -> str:
            return f"({env[word[0]]})" if word[0] in env else word[0]

        decl = self._declared(net)
        vhdl = decl is not None and decl.language is Language.VHDL
        text = _WORD_RE.sub(number, vhdl_name(text) if vhdl else text)
        if not _WORD_RE.search(text):
            value = eval_const_int(text)
            return None if value is None else frozenset({value})
        if decl is None:
            return None
        found = self._decls.values(decl.scope, text)
        if found is None and vhdl:  # of an architecture: a generic of its entity
            for unit in self._decls.lookup(decl.scope):
                if unit.kind is NodeKind.ARCHITECTURE and unit.file == decl.file:
                    held = self._decls.values(str(unit.attrs.get("of_entity")), text)
                    found = held if found is None else held and found | held
        return found

    # -- the bits of a net --------------------------------------------------- #
    def _dimensions(self, net: str) -> list[tuple[int | None, int | None]] | None:
        """``(left, right)`` of each dimension of *net*, one that differs per
        instance as ``None``; ``None`` for a type that is no array of bits."""
        if net not in self._dims:
            shape = self._decls.shape(net, False)
            dims: list[tuple[int | None, int | None]] | None = None
            decl = self._declared(net)
            if decl is not None and str(decl.attrs.get("type_text")).lower() in _VHDL_BITS:
                shape = "", []
            if shape is not None:
                dims = []
                for text in shape[1]:
                    left, _op, right = range_bounds(f"[{text}]")
                    if right:
                        dims.append((self._value(net, left, {}), self._value(net, right, {})))
                    else:  # ``[4]`` is ``[0:3]``
                        size = self._value(net, left, {})
                        dims.append((0, None if size is None else size - 1))
            self._dims[net] = dims
        return self._dims[net]

    @staticmethod
    def _size(dim: tuple[int | None, int | None]) -> int | None:
        left, right = dim
        return None if left is None or right is None else abs(left - right) + 1

    def _part(
        self, net: str, select: str, env: Env
    ) -> tuple[list[int], list[tuple[int | None, int | None]]] | None:
        """The indexes that *select* fixes, and the dimensions left behind them."""
        dims, steps = self._dimensions(net), split_select(select)
        if dims is None or steps is None or len(steps) > len(dims):
            return None
        fixed: list[int] = []
        for n, step in enumerate(steps):
            if step[0] == ".":
                return None
            left, op, right = range_bounds(step)
            a = self._value(net, left, env)
            if a is None:
                return None
            if not op:
                if not _inside(dims[n], a):
                    return None
                fixed.append(a)
                continue
            b = self._value(net, right, env)
            if b is None or n != len(steps) - 1:
                return None
            low, high = (a, a + b - 1) if op == "+:" else (a - b + 1, a) if op == "-:" else (a, b)
            low, high = min(low, high), max(low, high)
            if not _inside(dims[n], low) or not _inside(dims[n], high):
                return None
            return fixed, [(low, high) if _rising(dims[n]) else (high, low), *dims[n + 1 :]]
        return fixed, dims[len(steps) :]

    def _width(self, net: str, select: str, env: Env) -> int | None:
        part = self._part(net, select, env)
        if part is None:
            return None
        out = 1
        for dim in part[1]:
            size = self._size(dim)
            if size is None:
                return None
            out *= size
        return out

    def _key(self, net: str, select: str, at: int, env: Env) -> str | None:
        """The select of bit *at*, from the right, of the part *select* of *net*."""
        part = self._part(net, select, env)
        if part is None:
            return self._plain(net, select, env) if at == 0 else None
        indexes: list[int] = []
        for n, dim in reversed(list(enumerate(part[1]))):
            size = self._size(dim)
            if size is None and n:
                return None
            step = at if size is None else at % size
            at = 0 if size is None else at // size
            if _rising(dim):
                if dim[1] is None:
                    return None
                indexes.append(dim[1] - step)
            elif dim[1] is None:
                return None
            else:
                indexes.append(dim[1] + step)
        if at:
            return None
        return "".join(f"[{i}]" for i in [*part[0], *reversed(indexes)])

    def _plain(self, net: str, select: str, env: Env) -> str | None:
        """*select* with numbers, of a net whose dimensions are not known."""
        out = ""
        for step in split_select(select) or ():
            if step[0] == ".":
                out += step
                continue
            left, op, _right = range_bounds(step)
            value = None if op else self._value(net, left, env)
            if value is None:
                return None
            out += f"[{value}]"
        return out if out or not select else None

    def _place(self, net: str, key: str) -> int | None:
        """The place, from the right, of the bit *key* in all of *net*."""
        dims = self._dimensions(net)
        steps = split_select(key)
        if dims is None or steps is None or len(steps) != len(dims):
            return None
        at = 0
        for n, (step, dim) in enumerate(zip(steps, dims, strict=True)):
            size = self._size(dim)
            if (size is None and n) or dim[1] is None or step[0] == ".":
                return None
            index = int(step[1:-1])
            at = at * (size or 1) + abs(dim[1] - index)
        return at

    def _loop_key(self, name: str, loops: Mapping[str, Any] | None, env: Env) -> tuple[str, ...]:
        """The iterations that tell the net *name* from its other ones, when one
        of *loops* declares it."""
        depth = int(((loops or {}).get("nets") or {}).get(name, 0))
        return tuple(f"{var}={env[var]}" for var in (loops or {}).get("vars", ())[:depth])

    # -- loops --------------------------------------------------------------- #
    def _iterations(
        self, net: str, loops: Mapping[str, Any] | None, array: list[tuple[int, int]] | None = None
    ) -> list[dict[str, int]] | None:
        """The iterations of *loops* (and the elements of an instance *array*, as
        ``#0``, ``#1``), names resolved in the unit of *net*; ``None`` when they are
        not known or too many. One whose conditions are not known is there."""
        spec = loops or {}
        names = [str(v) for v in spec.get("vars", ())]
        ranges: list[tuple[int, int]] = []
        if len(set(names)) != len(names) or "" in names:
            return None
        literal, exprs = spec.get("ranges") or (), spec.get("exprs") or ()
        for n in range(len(names)):
            bounds = tuple(literal[n]) if n < len(literal) and literal[n] else None
            if bounds is None and n < len(exprs) and exprs[n]:
                bounds = self._range(net, exprs[n])
            if bounds is None:
                return None
            ranges.append((int(bounds[0]), int(bounds[1])))
        for n, bounds in enumerate(array or ()):
            names.append(f"#{n}")
            ranges.append(bounds)
        total = 1
        for low, high in ranges:
            total *= high - low + 1
        if total > MAX_ITERATIONS:
            return None
        out: list[dict[str, int]] = []
        for values in product(*(range(low, high + 1) for low, high in ranges)):
            env = dict(zip(names, values, strict=True))
            if False not in [self._holds(net, str(c), env) for c in spec.get("conds") or ()]:
                out.append(env)
        return out

    def _range(self, net: str, spec: Sequence[Any]) -> tuple[int, int] | None:
        """The least and the greatest index of a loop with the bounds *spec*
        (``eval_loop_range``) in any instance of the unit of *net*."""
        starts, ends = self._values(net, str(spec[0]), {}), self._values(net, str(spec[2]), {})
        found = [
            eval_loop_range([str(a), spec[1], str(b), spec[3]])
            for a in starts or ()
            for b in ends or ()
        ]
        known = [bounds for bounds in found if bounds is not None]
        if not known:
            return None
        return min(low for low, _high in known), max(high for _low, high in known)

    def _holds(self, net: str, cond: str, env: Env) -> bool | None:
        value = self._value(net, cond, env)
        return None if value is None else value != 0

    def _is_sure(self, made: _Assign, net: str, env: Env) -> bool:
        """Whether *made* is in the design for sure in the iteration *env*."""
        if not made.maybe:
            return True
        conds = made.loops.get("conds")
        if not conds or not made.only_loops:
            return False
        return all(self._holds(net, str(cond), env) for cond in conds)

    def _assign_envs(self, made: _Assign, net: str, key: Key) -> list[dict[str, int]]:
        """The iterations of *made* that may drive the bit *key* of *net*."""
        if not made.loops:
            return [{}]
        at = ("assign", made.proc)
        if at not in self._envs:
            self._envs[at] = self._iterations(net, made.loops)
        held = self._envs[at]
        if held is not None:
            return held
        # A range that is not known: the index itself says which iteration.
        names = [str(v) for v in made.loops.get("vars", ())]
        if len(names) > 2 or "" in names:
            return []
        values = {int(n) for n in re.findall(r"\d+", "".join(key[0]) + key[1])}
        return [dict(zip(names, each, strict=True)) for each in product(values, repeat=len(names))]

    def _use_loops(self, use: _Use) -> dict[str, Any] | None:
        attrs = self._inst_loops.get(use.inst, {})
        names = attrs.get("loop_vars")
        if not names:
            return None
        scopes = [str(scope) for scope in attrs.get("generate") or ()]
        return {
            "vars": names,
            "ranges": attrs.get("loop_ranges"),
            "exprs": attrs.get("loop_exprs"),
            "conds": attrs.get("loop_conds"),
            "nets": {
                net: sum(scope.endswith("[]") for scope in scopes[:depth])
                for net, depth in (attrs.get("loop_nets") or {}).items()
            },
        }

    def _array(self, use: _Use) -> list[tuple[int, int]] | None:
        """The index ranges of the instance array *use* is on; empty for none."""
        dims = split_array_dims(self._inst_loops.get(use.inst, {}).get("array"))
        out: list[tuple[int, int]] = []
        net = next(iter(use.nets.values()), ("", 0.0))[0]
        for text in dims or ():
            left, _op, right = range_bounds(f"[{text}]")
            a = self._value(net, left, {})
            b = self._value(net, right, {}) if right else None
            if a is None or (right and b is None):
                return None
            low, high = (0, a - 1) if b is None else (a, b)
            out.append((low, high))
        return out

    def _use_envs(self, use: _Use) -> list[dict[str, int]] | None:
        """The iterations and elements of the instance of *use*, ``None`` when
        they are not known."""
        at = ("use", use.inst)
        if at not in self._envs:
            array = self._array(use)
            net = next(iter(use.nets.values()), ("", 0.0))[0]
            self._envs[at] = (
                None
                if array is None
                else self._iterations(net, self._use_loops(use), [(min(a), max(a)) for a in array])
            )
        return self._envs[at]

    def _element_place(self, use: _Use, env: Env) -> int:
        """How many elements of the instance array stand right of that of *env*."""
        at = 0
        for n, (left, right) in enumerate(self._array(use) or ()):
            at = at * (abs(left - right) + 1) + abs(env.get(f"#{n}", right) - right)
        return at

    # -- what drives a bit ----------------------------------------------------- #
    def _bit(
        self,
        nets: Mapping[str, tuple[str, float]],
        loops: Mapping[str, Any] | None,
        env: Env,
        found: NetExpr,
    ) -> tuple[Bit, float] | None:
        """The net and key of a ``("bit", ...)`` of :func:`bit_of`."""
        _kind, name, select, at = found
        if name not in nets:
            return None
        net, conf = nets[name]
        key = self._key(net, select, at, env)
        return None if key is None else ((net, (self._loop_key(name, loops, env), key)), conf)

    def _widths(
        self, nets: Mapping[str, tuple[str, float]], env: Env
    ) -> Callable[[str, str], int | None]:
        return lambda name, select: (
            self._width(nets[name][0], select, env) if name in nets else None
        )

    def _counts(
        self, nets: Mapping[str, tuple[str, float]], env: Env
    ) -> Callable[[str], int | None]:
        net = next(iter(nets.values()), ("", 0.0))[0]
        return lambda text: self._value(net, text, env)

    def _places(
        self,
        expr: NetExpr,
        nets: Mapping[str, tuple[str, float]],
        loops: Mapping[str, Any] | None,
        env: Env,
        want: Bit,
    ) -> list[int]:
        """The places, from the right, of the bit *want* in *expr*."""
        widths, counts = self._widths(nets, env), self._counts(nets, env)
        out: list[int] = []
        base = 0
        for part in reversed(expr[1] if expr[0] == "cat" else (expr,)):
            width = width_of(part, widths, counts)
            if part[0] == "net" and nets.get(part[1], ("",))[0] == want[0]:
                _kind, name, select = part
                if self._loop_key(name, loops, env) == want[1][0]:
                    if not select and (at := self._place(want[0], want[1][1])) is not None:
                        out.append(base + at)
                    else:
                        known = 1 if width is None else min(width, _MAX_BITS)
                        out += [
                            base + at
                            for at in range(known)
                            if self._key(want[0], select, at, env) == want[1][1]
                        ]
            if width is None:
                break
            base += width
        return out

    def _through(
        self,
        kind: str,
        node: str,
        expr: NetExpr,
        at: int,
        nets: Mapping[str, tuple[str, float]],
        loops: Mapping[str, Any] | None,
        env: Env,
    ) -> _Source | None:
        """Bit *at* of *expr* as a source; ``None`` for a constant."""
        found = bit_of(expr, at, self._widths(nets, env), self._counts(nets, env))
        if found[0] == "constant":
            return None
        terms = found[1] if found[0] == "gate" else (found,) if found[0] == "bit" else ()
        bits = [self._bit(nets, loops, env, term) for term in terms]
        held = [bit for bit in bits if bit is not None]
        if not held or len(held) != len(bits):
            return _Source("maybe", node, tuple(env.items()), (), 1.0)
        return _Source(
            "gate" if found[0] == "gate" else kind,
            node,
            tuple(env.items()),
            tuple(dict.fromkeys(bit for bit, _conf in held)),
            min(conf for _bit, conf in held),
        )

    def _alias(self, name: str, other: str, key: Key) -> Key | None:
        """The bit of *other* that *key* of *name* is, for two whole nets of types
        that are not understood: the same member, or the same index of one type."""
        if not key[1]:
            select = self._key(other, "", 0, {})
            return None if select is None else ((), select)
        if key[1][0] == ".":
            return key
        a, b = self._declared(name), self._declared(other)
        if a is None or b is None or not a.attrs.get("type_text"):
            return None
        same = all(a.attrs.get(k) == b.attrs.get(k) for k in ("type_text", "unpacked_dims"))
        return key if same else None

    def sources(self, bit: Bit) -> list[_Source]:
        """What drives *bit*, as far as the design says."""
        if bit not in self._found:
            self._found[bit] = []  # a loop of assigns
            self._found[bit] = list(dict.fromkeys(self._sources(bit)))
        return self._found[bit]

    def _sources(self, bit: Bit) -> Iterable[_Source]:
        net, key = bit
        for made in self._assigns.get(net, ()):
            for env in self._assign_envs(made, net, key):
                sure = self._is_sure(made, net, env)
                conf = min(c for n, c in made.drives.values() if n == net)
                places = self._places(made.lhs, made.drives, made.loops, env, bit)
                if not places and made.whole and made.rhs[1] in made.reads:
                    if self._loop_key(made.lhs[1], made.loops, env) != key[0]:
                        continue
                    other, held = made.reads[made.rhs[1]]
                    if to := self._alias(net, other, ((), key[1])):
                        at = (other, (self._loop_key(made.rhs[1], made.loops, env), to[1]))
                        yield _Source(
                            "copy" if sure else "maybe",
                            made.proc,
                            tuple(env.items()),
                            (at,),
                            min(conf, held),
                        )
                for place in places:
                    found = self._through(
                        "copy", made.proc, made.rhs, place, made.reads, made.loops, env
                    )
                    if found is not None:
                        kind = "maybe" if not sure and found.kind == "copy" else found.kind
                        yield found._replace(kind=kind, conf=min(conf, found.conf))
        for formal, use in self._ports.get(net, ()):
            for env in self._use_envs(use) or ():
                loops = self._use_loops(use)
                conf = min(c for n, c in use.nets.values() if n == net)
                places = self._places(use.expr, use.nets, loops, env, bit)
                if not places and self._is_all(use, loops, env, key):
                    to = self._alias(net, formal, ((), key[1]))
                    if to is not None:
                        yield _Source("port", use.inst, tuple(env.items()), ((formal, to),), conf)
                for place in places:
                    if (inside := self._formal_place(use, formal, env, place)) is None:
                        continue
                    inner = self._key(formal, "", inside, {})
                    if inner is not None:
                        yield _Source(
                            "port", use.inst, tuple(env.items()), ((formal, ((), inner)),), conf
                        )

    def _is_scalar_use(self, use: _Use) -> bool:
        """Whether every element of the instance is connected to the same nets."""
        attrs = self._inst_loops.get(use.inst, {})
        words = set(_WORD_RE.findall(use.text))
        varies = {*(attrs.get("loop_vars") or ()), *(attrs.get("loop_nets") or ())}
        return self._bare(use) and not attrs.get("array") and words.isdisjoint(varies)

    @staticmethod
    def _bare(use: _Use) -> bool:
        return use.expr[0] == "net" and not use.expr[2]

    def _is_all(self, use: _Use, loops: Mapping[str, Any] | None, env: Env, key: Key) -> bool:
        """Whether *use* connects all of the net that *key* is a bit of."""
        return self._bare(use) and self._loop_key(use.expr[1], loops, env) == key[0]

    def _slice(self, use: _Use, formal: str, env: Env) -> int:
        """How many bits of the expression the elements right of that of *env*
        take: none when each element of the array takes all of it."""
        if not self._array(use):
            return 0
        whole = width_of(use.expr, self._widths(use.nets, env), self._counts(use.nets, env))
        each = self._width(formal, "", {})
        size = 1
        for left, right in self._array(use) or ():
            size *= abs(left - right) + 1
        if whole is None or each is None or whole != size * each:
            return 0
        return self._element_place(use, env) * each

    def _formal_place(self, use: _Use, formal: str, env: Env, place: int) -> int | None:
        """The bit of the port that bit *place* of the expression is."""
        at = place - self._slice(use, formal, env)
        width = self._width(formal, "", {})
        return None if at < 0 or (width is not None and at >= width) else at

    def up(self, use: _Use, env: Env, bit: Bit) -> _Source | None:
        """What the instance of *use* connects to the bit *bit* of its port."""
        formal, key = bit
        at = self._place(formal, key[1])
        if at is None:
            if not self._bare(use) or use.expr[1] not in use.nets:
                return None
            net, conf = use.nets[use.expr[1]]
            to = self._alias(formal, net, key)
            if to is None:
                return None
            loops = self._loop_key(use.expr[1], self._use_loops(use), env)
            return _Source("port", use.inst, tuple(env.items()), ((net, (loops, to[1])),), conf)
        at += self._slice(use, formal, env)
        found = self._through("port", use.inst, use.expr, at, use.nets, self._use_loops(use), env)
        return found if found is not None and found.kind == "port" else None

    # -- which bits are clocks --------------------------------------------------- #
    def _pins(self, node: str, net: str) -> list[tuple[Key | None, str, dict[str, int]]]:
        """``(bit, text, iteration)`` of each clock pin of *node* on *net*; no bit
        when it is not known."""
        attrs = self._pinned.get(node, {})
        name = self._name(net)
        texts = ((attrs.get("parts") or {}).get("c") or {}).get(name) or [""]
        loops: dict[str, Any] = attrs.get("loops") or {}
        envs = self._iterations(net, loops) if loops else [{}]
        out: list[tuple[Key | None, str, dict[str, int]]] = []
        for text in texts:
            if envs is None:
                here = name in (loops.get("nets") or {})
                known = not here and set(_WORD_RE.findall(text)).isdisjoint(loops["vars"])
                select = self._key(net, text, 0, {}) if known else None
                out.append((None if select is None else ((), select), text, {}))
                continue
            for env in envs:
                select = self._key(net, text, 0, env)
                key = None if select is None else (self._loop_key(name, loops, env), select)
                out.append((key, text, env))
        return out

    def _want(self, bits: Iterable[Bit]) -> None:
        """Note the clock *bits* and all bits on the way to their sources."""
        todo = [(bit, True) for bit in bits]  # whether it clocks something
        gated: list[_Source] = []  # which term is the clock?
        while todo:
            while todo:
                bit, hot = todo.pop()
                net, key = bit
                if key in self._wanted[net] and (not hot or bit in self._clocks):
                    continue
                self._wanted[net].add(key)
                if hot:
                    self._clocks.add(bit)
                    if not key[1]:
                        self._hot.add(self._find(net))
                for source in self.sources(bit):
                    if source.kind == "gate":
                        gated.append(source)
                    else:
                        todo += [(b, hot) for b in source.bits]
                for use in self._uses.get(net, ()):
                    if self._use_envs(use) is None and not self._is_scalar_use(use):
                        self._undecided.add((use.inst, "", use.text))
                todo += [(b, hot) for b in self._outside(bit)]
            self._is_clock.clear()
            for source in gated:
                for term in source.bits:
                    if term not in self._clocks and self._is_hot(term):
                        todo.append((term, True))
                    elif self._wanted.get(term[0]) and term[1] not in self._wanted[term[0]]:
                        # Its net is one of several: it must not stand for them.
                        todo.append((term, False))

    def _outside(self, bit: Bit) -> Iterable[Bit]:
        """The bits that the instances connect to *bit* of an input port."""
        for use in self._uses.get(bit[0], ()):
            for env in self._use_envs(use) or ():
                if (outside := self.up(use, env, bit)) is not None:
                    yield from outside.bits

    def _is_hot(self, bit: Bit) -> bool:
        """Whether *bit* is a clock: a clock pin's, or made from one by copies,
        connections and gates (``clocks.gate_sources``)."""
        if bit not in self._is_clock:
            seen = {bit}
            todo = [bit]
            hot = False
            while todo and not hot:
                at = todo.pop()
                hot = (
                    at in self._clocks
                    or self._is_clock.get(at, False)
                    or (not at[1][1] and self._find(at[0]) in self._hot)
                )
                behind = {b for source in self.sources(at) for b in source.bits}
                todo += sorted(behind.union(self._outside(at)) - seen)
                seen |= behind.union(todo)
            self._is_clock.update(dict.fromkeys([bit] if hot else seen, hot))
        return self._is_clock[bit]

    def _merge(self, nets: Iterable[str]) -> None:
        """Leave *nets*, and every net connected as a whole to one, one clock."""
        todo = list(nets)
        while todo:
            net = todo.pop()
            if net in self._merged:
                continue
            self._merged.add(net)
            for use in self._uses.get(net, ()):
                if self._bare(use) and use.expr[1] in use.nets:
                    todo.append(use.nets[use.expr[1]][0])
            todo += [formal for formal, use in self._ports.get(net, ()) if self._bare(use)]
            for made in self._assigns.get(net, ()):
                if made.whole and made.rhs[1] in made.reads:
                    todo.append(made.reads[made.rhs[1]][0])

    # -- one clock or several ------------------------------------------------- #
    def _is_driven(self, net: str) -> bool:
        if self._driven is None:
            self._driven = {self._find(n) for n in self._drives()}
        return self._find(net) in self._driven

    def _gated(self, bits: Sequence[Bit]) -> tuple[Bit | None, str]:
        """The clock among the terms of a gate (``clocks.gate_sources``): with an
        empty text when the gate only gates it, else what keeps it apart."""
        hot = [b for b in bits if self._is_hot(b)]
        if not hot:  # a clock that clocks nothing but this: no process drives it
            hot = [b for b in bits if not self._is_driven(b[0])]
        others = [b for b in bits if b not in hot]
        if len(hot) != 1:
            return None, ""
        free = [b for b in others if not self._is_driven(b[0])]
        if not free:
            return hot[0], ""
        # An enable that no process drives may be a clock; but in ``clk & en[i]``
        # alone it does not choose between two.
        return (hot[0], free[0][0]) if len(others) == 1 else (None, "")

    def trace(self, bit: Bit, stack: tuple[Any, ...] = ()) -> tuple[Any, ...]:
        """Where the clock on *bit* comes from, as far as it is certain:
        ``(bit, instances it is inside of, what gates it)``. *stack* are the
        instances the walk has gone into."""
        gates: tuple[str, ...] = ()
        seen: set[Any] = set()
        while (bit, stack) not in seen and len(seen) < _MAX_STEPS:
            seen.add((bit, stack))
            found = self.sources(bit)
            if not found and stack and self._is_input(bit[0]):
                use = (
                    next(u for u in self._uses[bit[0]] if u.inst == stack[-1][0])
                    if any(u.inst == stack[-1][0] for u in self._uses[bit[0]])
                    else None
                )
                source = None if use is None else self.up(use, dict(stack[-1][1]), bit)
                if source is None:
                    break
                bit, stack = source.bits[0], stack[:-1]
                continue
            if len(found) != 1 or found[0].kind == "maybe":
                break
            source = found[0]
            if source.kind == "gate":
                clock, free = self._gated(source.bits)
                if clock is None:
                    break
                if free:
                    gates = (*gates, free)
                bit = clock
                continue
            if source.kind == "port":
                stack = (*stack, (source.node, source.env))
            bit = source.bits[0]
        return bit, stack, gates

    def same(self, one: Bit, other: Bit, depth: int = 0) -> bool:
        """Whether two bits of nets of one unit are one clock in every instance."""
        a, b = self.trace(one), self.trace(other)
        if a == b:
            return True
        if a[1] or b[1] or a[2] != b[2] or depth > 16:
            return False
        key = frozenset({a[0], b[0]})
        if key not in self._same:
            self._same[key] = False  # a recursive instance
            if self._same_gate(a[0], b[0]):
                self._same[key] = True
                return True
            self._same[key] = self._same_outside(a[0], b[0], depth)
        return self._same[key]

    def _same_gate(self, one: Bit, other: Bit) -> bool:
        """Whether two bits are gated alike (``clk & en[0]``, ``clk & en[1]``) by
        nets that all may be the clock: then they are taken for one, and it is
        said that this is not known."""
        found = [self.sources(one), self.sources(other)]
        if any(len(held) != 1 or held[0].kind != "gate" for held in found):
            return False
        terms = [held[0].bits for held in found]
        if any(self._is_hot(b) for held in terms for b in held):
            return False
        if sorted(b[0] for b in terms[0]) != sorted(b[0] for b in terms[1]):
            return False
        shared = {b for b in terms[0] if b in terms[1] and not self._is_driven(b[0])}
        if not shared:
            return False
        for bit, held in zip((one, other), terms, strict=True):
            text = " & ".join(self._name(net) + key_label(key) for net, key in held)
            self._undecided.add((bit[0], "", text))
        return True

    def _same_outside(self, one: Bit, other: Bit, depth: int) -> bool:
        if not self._is_input(one[0]) or not self._is_input(other[0]):
            return False
        if self.sources(one) or self.sources(other):
            return False
        uses = {u.inst: u for u in self._uses[one[0]]}
        others = {u.inst: u for u in self._uses[other[0]]}
        if not uses or uses.keys() != others.keys():
            return False
        if len(self._uses[one[0]]) != len(uses) or len(self._uses[other[0]]) != len(others):
            return False  # several connections, of `ifdef branches
        for inst, use in uses.items():
            envs = self._use_envs(use)
            if envs is None:
                return False
            for env in envs:
                a, b = self.up(use, env, one), self.up(others[inst], env, other)
                if a is None or b is None or not self.same(a.bits[0], b.bits[0], depth + 1):
                    return False
        return True

    def _is_whole(self, net: str, keys: Iterable[Key]) -> bool:
        """Whether *keys* are all bits of *net*; the others of it may be data."""
        dims = self._dimensions(net)
        if dims is None:
            return False
        size = 1
        for dim in dims:
            size *= self._size(dim) or 0
        return size == len({key[1] for key in keys})

    def _classes(self, net: str) -> dict[Key, Key]:
        """Each clock bit of *net* -> the first that is the same clock."""
        out: dict[Key, Key] = {}
        firsts: list[Key] = []
        for key in sorted(self._wanted[net], key=_key_order):
            first = next((k for k in firsts if self.same((net, k), (net, key))), None)
            if first is None:
                firsts.append(key)
            out[key] = key if first is None else first
        return out

    # -- the result ---------------------------------------------------------- #
    def run(self) -> ClockBits | None:
        out = ClockBits()
        pins: dict[tuple[str, str], list[tuple[Key | None, str, dict[str, int]]]] = {}
        # What a whole net on a clock pin gates or copies is known from the start.
        self._hot = {self._find(net) for _node, net in self._clocked}
        merged: set[str] = set()
        wanted: list[Bit] = []
        for node, net in self._clocked:
            pins[node, net] = found = self._pins(node, net)
            for key, text, _env in found:
                if key is None:
                    merged.add(net)
                    self._undecided.add((node, self._name(net), text))
                else:
                    wanted.append((net, key))
        self._want(wanted)
        self._merge(merged)
        # As a net that data is read from, these are clocks (``AliasView.bit_nets``).
        direct = {net for _node, net in self._clocked}
        ids: dict[Bit, str] = {}
        for net in sorted(self._wanted):
            if not self._wanted[net]:
                continue
            if net in self._merged:
                ids.update({(net, key): net for key in self._wanted[net]})
                continue
            first = self._classes(net)
            if len(set(first.values())) == 1 and (net in direct or self._is_whole(net, first)):
                ids.update({(net, key): net for key in first})
            else:
                named = {key: bit_id(net, key_label(k)) for key, k in first.items()}
                ids.update({(net, key): bit for key, bit in named.items()})
                out.nets[net] = {key[1]: bit for key, bit in named.items() if not key[0]}
            # A bit that is no clock pin's must not name the clock of another.
            if net not in out.nets and any(key[1] for key in first):
                out.nets[net] = {key[1]: net for key in first if not key[0]}
        self._emit_clocked(out, pins, ids)
        for bit in sorted(ids):
            if bit[0] not in self._merged:
                self._emit_sources(out, bit, ids)
            self._emit_uses(out, bit, ids)
        out.assigns = sorted(set(out.assigns))
        out.gates = sorted(set(out.gates))
        out.net_gates = sorted(set(out.net_gates))
        self._join_elements(out)
        out.undecided = sorted(self._undecided)
        return out

    def _emit_clocked(self, out: ClockBits, pins: Any, ids: dict[Bit, str]) -> None:
        by_node: dict[str, list[tuple[str, str, dict[str, int]]]] = defaultdict(list)
        for (node, net), found in pins.items():
            for key, _text, env in found:
                by_node[node].append((net, net if key is None else ids[net, key], env))
        for node, rows in by_node.items():
            # The iterations with the same clocks are one process.
            clocks: dict[tuple[tuple[str, int], ...], set[tuple[str, str]]] = defaultdict(set)
            for net, bit, env in rows:
                clocks[tuple(env.items())].add((net, bit))
            groups: dict[frozenset[tuple[str, str]], list[dict[str, int]]] = defaultdict(list)
            always = clocks.pop((), set()) if len(clocks) > 1 else set()
            for at, held in clocks.items():
                groups[frozenset(held | always)].append(dict(at))
            for nets, envs in groups.items():
                here = node
                if len(groups) > 1:
                    here = bit_id(node, ",".join(f"{k}={v}" for k, v in envs[0].items()))
                    out.copies.setdefault(node, []).append(here)
                    out.iterations[here] = envs
                for net, bit in sorted(nets):
                    rows_ = out.clocked.setdefault((node, net), [])
                    if (here, bit) not in rows_:
                        rows_.append((here, bit))

    @staticmethod
    def _join_elements(out: ClockBits) -> None:
        """One binding for all elements of an instance that are on the same clocks:
        only the others are analysed one by one."""
        rows: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
        for inst, _key, formal, actual, _conf in out.bindings:
            rows[inst][formal].add(actual)
        several = {i for i, held in rows.items() if any(len(nets) > 1 for nets in held.values())}
        out.bindings = sorted(
            {(i, key if i in several else "", f, a, c) for i, key, f, a, c in out.bindings}
        )
        out.elements = {inst: held for inst, held in out.elements.items() if inst in several}

    def _id(self, bit: Bit, ids: dict[Bit, str]) -> str:
        return ids.get(bit, bit[0])

    def _emit_sources(self, out: ClockBits, bit: Bit, ids: dict[Bit, str]) -> None:
        here = ids[bit]
        for source in self.sources(bit):
            if source.kind == "copy":
                there = self._id(source.bits[0], ids)
                if (here, there) != (bit[0], source.bits[0][0]):
                    out.replaced.add((source.node, bit[0], source.bits[0][0]))
                out.assigns.append((source.node, here, there, source.conf))
                out.fed.add(here)
            elif source.kind == "gate":
                terms = sorted({self._id(b, ids) for b in source.bits})
                nets = sorted({b[0] for b in source.bits})
                if here not in terms:
                    out.gates.append((source.node, here, tuple(terms), source.conf))
                if bit[0] not in nets:
                    out.net_gates.append((source.node, bit[0], tuple(nets), source.conf))
            elif source.kind == "port":
                formal = source.bits[0]
                if formal not in ids:
                    continue
                if formal[0] in self._merged and here != bit[0]:
                    continue
                use = next(
                    u for f, u in self._ports[bit[0]] if f == formal[0] and u.inst == source.node
                )
                self._bind(out, use, source, ids[formal], here, ids, (formal[0], bit[0]))
                out.fed.add(here)

    def _emit_uses(self, out: ClockBits, bit: Bit, ids: dict[Bit, str]) -> None:
        for use in self._uses.get(bit[0], ()):
            for env in self._use_envs(use) or ():
                source = self.up(use, env, bit)
                if source is None or source.bits[0] not in ids:
                    continue
                net = source.bits[0]
                if bit[0] in self._merged and ids[net] != net[0]:
                    continue
                self._bind(out, use, source, ids[bit], ids[net], ids, (bit[0], net[0]))
                out.fed.add(ids[bit])

    def _bind(
        self,
        out: ClockBits,
        use: _Use,
        source: _Source,
        formal: str,
        actual: str,
        ids: dict[Bit, str],
        nets: tuple[str, str],
    ) -> None:
        """The binding of *formal* to *actual* in one iteration of the instance."""
        if (formal, actual) != nets:
            out.replaced.add((use.inst, *nets))
        if source.env:
            valid = tuple(tuple(env.values()) for env in self._use_envs(use) or ())
            ranges = tuple((min(v), max(v)) for v in zip(*valid, strict=True))
            out.elements[use.inst] = (ranges, valid)
        key = "".join(f"[{value}]" for _name, value in source.env)
        out.bindings.append((use.inst, key, formal, actual, source.conf))


def shape_undecided(
    analyses: Iterable[ClockBits | None], qual_of: Callable[[str], str]
) -> dict[str, Any]:
    """The payload key for the clock pins that may be on several bits of a net
    (:attr:`ClockBits.undecided`) in some of the *analyses* (one per compile, #639):
    ``undecided_clock_bits``, with their number and the first :data:`MAX_UNDECIDED`.
    Shared by both builders."""
    found = {each for bits in analyses if bits is not None for each in bits.undecided}
    if not found:
        return {}
    shown = sorted(f"{qual_of(node)} ({net}{text})" for node, net, text in found)
    return {"undecided_clock_bits": {"count": len(shown), "pins": shown[:MAX_UNDECIDED]}}


def undecided_lines(payload: Mapping[str, Any]) -> list[str]:
    """The build warning for :func:`shape_undecided`."""
    held = payload.get("undecided_clock_bits")
    if not held:
        return []
    more = held["count"] - len(held["pins"])
    return [
        f"the bit of a net that is the clock is not known at {'; '.join(held['pins'])}"
        f"{f' (+{more} more)' if more else ''}: the bits of that net are taken for one clock "
        "there, so a crossing between them is not listed"
    ]


def is_gate(expr: NetExpr) -> bool:
    """Whether some bit of *expr* is a gate."""
    if expr[0] == "gate":
        return True
    if expr[0] == "cat":
        return any(is_gate(part) for part in expr[1])
    return expr[0] == "times" and is_gate(expr[2])


def _key_order(key: Key) -> tuple[Any, ...]:
    numbers = [int(n) for n in re.findall(r"\d+", key_label(key))]
    return numbers, key_label(key)


def _rising(dim: tuple[int | None, int | None]) -> bool:
    """Whether the leftmost index is the smallest (``[0:3]``)."""
    left, right = dim
    if left is None or right is None:
        return left == 0
    return left < right


def _inside(dim: tuple[int | None, int | None], index: int) -> bool:
    known = [end for end in dim if end is not None]
    return len(known) < 2 or min(known) <= index <= max(known)


def _port_expr(text: str, nets: Mapping[str, Any]) -> NetExpr:
    """The expression of a port connection; VHDL writes ``ck(1)`` for ``ck[1]``."""
    expr = read_net_expr(text)
    if expr != UNKNOWN:
        if expr[0] == "net" and expr[1] not in nets and vhdl_name(expr[1]) in nets:
            return ("net", vhdl_name(expr[1]), expr[2])
        return expr
    if found := _VHDL_PART_RE.fullmatch(text):
        name, select = vhdl_name(found[1]), vhdl_select(found[2])
        if name in nets and split_select(select) is not None:
            return ("net", name, select)
    return UNKNOWN
