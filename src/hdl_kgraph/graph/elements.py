"""Which bit of a wide register crosses: the elements its readers take (#548).

A register of eight bits whose clock-crossing readers all read ``q[1]`` hands
one bit over, so two flops behind it are a synchronizer. The width of ``q``
alone says otherwise: :mod:`hdl_kgraph.graph.synchronizers` asks
:meth:`ElementReads.one_bit` before it calls such a crossing ``multi_bit_n_flop``.

The answer is ``True`` only when the graph shows it, for **every** read of the
register that reaches the capture clock, directly or through combinational
logic and ports:

* each says which element it reads (``attrs["elements"]`` on the PROCESS, SV
  parser), and all read the same one. A second element, a slice, the whole net,
  a variable or generate index, a VHDL process and a select on a port
  connection (``.d(q[1])``) are other reads;
* the index is a number, or made of parameters that have one known value
  (:meth:`ElementReads._constant`);
* the net, as declared where it is read, has as many dimensions as the select
  has indices (:func:`bit_dimensions`), so what is left is one bit;
* the register is not connected where the graph loses sight of it: to a
  black box, by a ``bind``, to an instance array whose elements may share it
  out. An expression on a port (``.d(~q[2])``) is followed like any read of
  the whole register;
* nothing reads the register, or a net its value gets to, in a way the graph has
  no edge for. Above all a hierarchical reference (``u.q[2]``, ``bus.q[2]``,
  ``$root.top.q[2]``, a VHDL external name): any net of a name that some
  design unit has behind a dot (``attrs["member_names"]``) counts as read by
  it, wherever it is declared; only a net analysed per instance keeps to the
  references to its instance. And a few constructs of its own unit
  (``attrs["unseen_reads"]``): an ``initial`` block, a ``let``, a clocking
  block, a modport expression.

Anything else stays as wide as the register. Shared by the NetworkX and SQL
paths, which differ only in how they look the design up (:class:`Design`).
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Protocol

from hdl_kgraph.graph.const_expr import eval_const_int, split_array_dims
from hdl_kgraph.names import vhdl_name
from hdl_kgraph.schema import Language, NodeKind

_NAME_RE = re.compile(r"(?<![\w$'])[A-Za-z_]\w*")
#: Words of a declared type that say nothing about its width.
_MODIFIERS = frozenset(
    {"input", "output", "inout", "ref", "var", "signed", "unsigned"}
    | {"wire", "tri", "wand", "wor", "uwire", "tri0", "tri1", "trireg", "triand", "trior"}
)
_ONE_BIT = frozenset({"logic", "reg", "bit"})
#: Integer types: a vector without a written range.
_VECTORS = frozenset({"byte", "shortint", "int", "longint", "integer"})
#: Kinds that may give a type name another meaning than a TYPEDEF's.
_OTHER_TYPES = frozenset(
    {NodeKind.ENUM, NodeKind.STRUCT, NodeKind.CLASS, NodeKind.INTERFACE, NodeKind.PARAMETER}
)
_UNITS = frozenset(
    {NodeKind.MODULE, NodeKind.INTERFACE, NodeKind.PROGRAM, NodeKind.CHECKER, NodeKind.PACKAGE}
)
#: The implicit label of an unnamed generate block (§27.6).
_UNNAMED_RE = re.compile(r"genblk\d+")
#: What pass 1 notes of reads without an edge (:meth:`Design.unseen`).
UNSEEN_ATTRS = ("member_names", "unseen_reads", "block_names")
#: The connection of every port to the net of its name.
ALL_NETS = ".*"
_NETS = frozenset({NodeKind.SIGNAL, NodeKind.PORT})
#: The port directions that give a connection a data flow.
_FLOWING = frozenset({"input", "output", "inout", "in", "out", "buffer"})
#: Nested names a parameter's default may go through.
_MAX_DEPTH = 16


@dataclass(frozen=True)
class Decl:
    """One node, as :meth:`Design.named` finds it."""

    id: str
    kind: NodeKind
    name: str
    #: The dotted path of the unit it is declared in, ``""`` at file scope.
    scope: str
    file: str
    language: Language
    attrs: dict[str, Any] = field(hash=False)


@dataclass(frozen=True)
class PortRead:
    """A port connection that reads a net (``derived: "connects"``), once per
    port *formal* it may be."""

    inst: str
    formal: str
    net: str
    net_name: str
    expr: str
    select: bool
    arrayed: bool  # of an instance array


class Design(Protocol):
    """What :class:`ElementReads` looks up in the linked design."""

    def named(self, name: str) -> list[Decl]:
        """Every declaration called *name*."""

    def overrides(self, unit: str) -> list[list[Any]]:
        """Per instance of the design unit *unit* (its dotted path), the
        ``param_overrides``; an elaborated copy of one is none."""

    def port_reads(self) -> Iterable[PortRead]: ...

    def odd_connections(self) -> Iterable[tuple[str, str]]:
        """``(scope, expression)`` of the connections that carry no data flow:
        to a black box, to no port at all, to a port without a direction, and
        those of a ``bind`` at file scope (scope ``""``). ``.*`` for all nets of
        the scope."""

    def nets(self, scope: str) -> list[str]:
        """The ids of the ports and signals declared in *scope*."""

    def all_nets(self) -> Iterable[tuple[str, str, str]]:
        """``(id, qualified name, name)`` of every port and signal."""

    def unseen(self) -> Iterable[tuple[str, Any, Any, Any]]:
        """``(qualified name, member_names, unseen_reads, block_names)`` of each
        node that has one of the three attrs."""

    def uncertain(self) -> tuple[bool, bool]:
        """Whether some unit has a ``defparam``, and whether some imported
        package is not in the design."""


def decl_scope(qualified: str, name: str) -> str:
    """The scope part of *qualified*, which ends in *name*."""
    return qualified[: -len(name)].rstrip(".") if qualified.endswith(name) else qualified


def decl_from(
    node_id: str, kind: str, name: str, qualified: str, file: str, language: str, attrs: Any
) -> Decl:
    """The :class:`Decl` of one node's columns."""
    scope = decl_scope(qualified, name)
    return Decl(node_id, NodeKind(kind), name, scope, file, Language(language), attrs)


def port_read_from(
    inst: str, formal: str, net: str, net_name: str, expr: Any, select: Any, array: Any
) -> PortRead:
    """The :class:`PortRead` of one edge's columns."""
    text = str(expr or "").strip()
    return PortRead(inst, formal, net, net_name, text, select == "static", bool(array))


def odd_connection(
    qualified: str, name: str, expr: Any, port_name: Any, port: tuple[str, Any, Any]
) -> tuple[str, str] | None:
    """The :meth:`Design.odd_connections` row of a connection of the instance
    *name* to *port* (its kind, ``unresolved`` and ``direction``), if it is one."""
    scope = decl_scope(qualified, name)
    kind, unresolved, direction = port
    if scope and kind == NodeKind.PORT.value and not unresolved and direction in _FLOWING:
        return None
    text = str(expr or "")
    return scope, str(port_name or ALL_NETS) if text == ALL_NETS else text


def _folded(name: str) -> str:
    """*name* as a VHDL and a SystemVerilog spelling of it have in common, plain
    or escaped. Two names may share one: then both count."""
    return re.sub(r"[^\w$]", "_", name.strip("\\")).lower()


def unseen_nets(design: Design) -> tuple[set[str], dict[str, set[str]]]:
    """The ids of the nets that something may read without an edge that says
    so (``member_names`` and ``unseen_reads`` of the design). Apart, those that
    one of these references reads only in the instance it names: each with the
    names before the dot (:func:`_folded`)."""
    rows = sorted(design.unseen(), key=lambda row: row[0])
    members: dict[str, set[str]] = defaultdict(set)
    for _scope, names, _reads, _blocks in rows:
        for held in names or ():
            before, _dot, name = held.rpartition(".")
            members[_folded(name)].add(_folded(before))
    local: dict[str, set[str]] = defaultdict(set)
    blocks: dict[str, set[str]] = defaultdict(set)
    for scope, _names, reads, labels in rows:
        blocks[scope].update(_folded(label) for label in labels or ())
        for by, names in (reads or {}).items():
            if not by or _folded(by) in members:
                local[scope].update(names)
    nets: set[str] = set()
    in_instance: dict[str, set[str]] = {}
    if not members and not local:
        return nets, in_instance
    for net, qualified, name in design.all_nets():
        scope = decl_scope(qualified, name)
        if name in local.get(scope, ()):
            nets.add(net)
        elif before := members.get(_folded(name)):
            if (
                "" in before
                or before & blocks[scope]
                or _is_unit(design, scope, before)
                or any(_UNNAMED_RE.fullmatch(held) for held in before)
                or any(d.id == net and _in_a_block(d) for d in design.named(name))
            ):
                nets.add(net)
            else:
                in_instance[net] = before
    return nets, in_instance


def _is_unit(design: Design, scope: str, before: set[str]) -> bool:
    """Whether a name of *before* may stand for every instance of the unit
    *scope*: its own, and for an interface that of any port it is behind."""
    path = _folded(scope)
    return any(path == name or path.endswith(f"_{name}") for name in before) or any(
        d.kind is NodeKind.INTERFACE for d in design.named(scope.rpartition(".")[2])
    )


def _in_a_block(net: Decl) -> bool:
    """Whether *net* may be declared in a block whose label is not known: a
    VHDL signal."""
    return net.language is Language.VHDL and net.kind is not NodeKind.PORT


#: A constrained VHDL array of single bits.
_VHDL_VECTOR_RE = re.compile(
    r"(?:std_u?logic_vector|bit_vector|(?:unresolved_)?(?:un)?signed)\s*"
    r"\((?P<left>[^()]+?)\s+(?:downto|to)\s+(?P<right>[^()]+)\)",
    re.IGNORECASE,
)


def bit_dimensions(type_text: str, unpacked: str) -> tuple[list[str], str] | None:
    """The dimensions of a declaration, and the type name they multiply
    (``""`` when that is a single bit); ``None`` for a type not understood."""
    if vector := _VHDL_VECTOR_RE.fullmatch(type_text.strip()):  # #574
        return [f"{vector['left']}:{vector['right']}"], ""
    at = type_text.find("[")
    words = (type_text if at < 0 else type_text[:at]).split()
    dims: list[str] = []
    for text in (type_text[at:] if at >= 0 else "", unpacked):
        if text.strip():
            parts = split_array_dims(text)
            if parts is None:
                return None
            dims += parts
    words = [w for w in words if w not in _MODIFIERS]
    if not words or (len(words) == 1 and words[0] in _ONE_BIT):
        return dims, ""
    if len(words) > 1:
        return None
    if words[0] in _VECTORS:
        return ["31:0", *dims], ""
    return dims, words[0]


#: ``(net id as read, index texts)``.
_Element = tuple[str, tuple[str, ...]]


class ElementReads:
    """The element reads of one CDC analysis (*index*, a ``clocks.CdcIndex``)."""

    def __init__(
        self,
        design: Design,
        index: Any,
        base_id: Callable[[str], str],
        name_of: Callable[[str], str],
        find: Callable[[str], str],
        roots_of: Callable[[str], Iterable[str]],
        copies: Callable[[str], Iterable[tuple[str, str]]],
        pairs: Callable[[str, str, str], Iterable[tuple[str, str]]],
        dropped: Iterable[str] = (),
        same_clock: Callable[[str, str], bool] = lambda a, b: a == b,
    ) -> None:
        self._design = design
        self._ix = index
        self._base = base_id
        self._name_of = name_of
        self._find = find
        self._roots_of = roots_of
        #: ``(alias root, instance)`` of each copy of a net, ``""`` for one that
        #: stands for all instances.
        self._copies = copies
        self._pairs = pairs
        #: Nets a port reads an element of over no link (``select_links``).
        self._dropped = dropped
        self._same_clock = same_clock
        self._read_ports = False
        #: Nets read where the graph does not follow.
        self._hidden: set[str] = set()
        #: Nets a port of an instance array reads: its elements may each take
        #: another part.
        self._split: set[str] = set()
        #: net -> the ports an expression on them reads it into.
        self._flows: dict[str, set[str]] = defaultdict(set)
        #: Some connection may read any net at all.
        self._lost = False
        self._clocks = {root for root, _conf in index.proc_domain.values()}.union(
            *index.ambiguous_roots.values()
        )
        self._uncertain: tuple[bool, bool] | None = None
        self._named: dict[str, list[Decl]] = {}
        self._values: dict[tuple[str, str], int | None] = {}
        self._arrived: dict[tuple[str, str], bool] = {}

    def one_bit(
        self,
        root: str,
        capture: str,
        element_of: Callable[[str, str], tuple[str, ...] | None],
    ) -> bool:
        """Whether all that crosses from the register *root* into the clock
        *capture* is one bit. *element_of* is the element a process (real id)
        reads of a net (real id), or ``None`` for all of it."""
        self._follow_ports()
        if self._lost or root in self._hidden or root in self._split:
            return False
        if any(self._arrives(port, capture) for port in self._flows.get(root, ())):
            return False
        found: set[_Element] = set()
        copies: set[str] = set()
        for proc in self._ix.readers.get(root, ()):
            if not self._reaches(proc, capture):
                continue
            if proc in self._ix.links:
                return False
            reader = proc if proc in self._ix.expressions else self._base(proc)
            for net in {sig for r, _conf, sig in self._ix.reads.get(proc, ()) if r == root}:
                element = element_of(reader, self._base(net))
                if element is None:
                    return False
                found.add((self._base(net), element))
                copies.add(net)
        if not found:
            return False
        nets = {net for net, _element in found}
        shapes = {net: self._shape(net, len(copies) > 1) for net in nets}
        for net, element in found:
            shape = shapes[net]
            if shape is None or len(shape[1]) != len(element):
                return False
            if any(not self._constant(shape[0], text) for text in element):
                return False
        if len(found) == 1:
            return True
        # Read under several names: the same place in the same shape.
        elements = {element for _net, element in found}
        dims = {tuple(shape[1]) for shape in shapes.values() if shape is not None}
        return (
            len(elements) == 1
            and len(dims) == 1
            and not _NAME_RE.search(" ".join([*next(iter(elements)), *next(iter(dims))]))
        )

    def is_bit(self, net: str, element: tuple[str, ...]) -> bool:
        """Whether the element *element* of the net *net* (real id) is one bit."""
        shape = self._shape(net, False)
        return shape is not None and len(shape[1]) == len(element)

    def _reaches(self, proc: str, capture: str) -> bool:
        """Whether what *proc* reads can end in a register of *capture*,
        through any amount of unclocked processes and port connections. What
        makes a clock counts, whichever clock it is."""
        domain = self._ix.proc_domain.get(proc)
        if domain is not None:
            return self._same_clock(domain[0], capture)
        if proc in self._ix.ambiguous:
            clocks = self._ix.ambiguous_roots.get(proc, ())
            return any(self._same_clock(clock, capture) for clock in clocks)
        return any(self._arrives(net, capture) for net, _c, _s in self._ix.drives.get(proc, ()))

    def _arrives(self, net: str, capture: str) -> bool:
        """:meth:`_reaches` for what the net *net* carries."""
        key = (net, capture)
        if key in self._arrived:
            return self._arrived[key]
        seen, frontier = {net}, [net]
        found = False
        while frontier and not found:
            at = frontier.pop()
            if at in self._clocks or at in self._hidden:
                found = True
                break
            onward = set(self._flows.get(at, ()))
            for reader in self._ix.readers.get(at, ()):
                if reader in self._ix.proc_domain or reader in self._ix.ambiguous:
                    found = found or self._reaches(reader, capture)
                else:
                    onward.update(root for root, _c, _s in self._ix.drives.get(reader, ()))
            frontier += sorted(onward - seen)
            seen |= onward
        self._arrived[key] = found
        return found

    def _follow_ports(self) -> None:
        """Sort the port connections that are neither a net's other name nor a
        select link: an expression is followed into its port; a black box, a
        connection to no port, a ``bind`` (which any net of the name may be
        the one of) and a hierarchical reference are where the graph loses
        sight."""
        if self._read_ports:
            return
        self._read_ports = True
        nets, in_instance = unseen_nets(self._design)
        for net, before in sorted(in_instance.items()):
            self._hidden.update(
                root
                for root, inst in self._copies(net)
                if not inst or _folded(self._name_of(inst)) in before
            )
        carried = {
            (net, port)
            for x in self._ix.expressions
            for net, _c, _s in self._ix.reads.get(x, ())
            for port, _c, _s in self._ix.drives.get(x, ())
        }
        for read in self._design.port_reads():
            if read.net.startswith("unresolved:"):  # a `bind` in another unit
                nets.update(self._nets_named(read.net_name))
            elif read.select:
                continue
            elif read.net_name not in (read.expr, vhdl_name(read.expr)):
                for formal, actual in self._pairs(read.inst, read.formal, read.net):
                    pair = self._find(actual), self._find(formal)
                    if pair not in carried:  # else judged as the reader it is
                        self._flows[pair[0]].add(pair[1])
            elif read.arrayed:
                self._split.update(self._roots_of(read.net))
        for scope, expr in sorted(set(self._design.odd_connections())):
            if expr == ALL_NETS and not scope:
                self._lost = True
            elif expr == ALL_NETS:
                nets.update(self._design.nets(scope))
            for name in set(_NAME_RE.findall(expr)):
                nets.update(self._nets_named(name, scope))
        self._hidden.update(self._find(net) for net in self._dropped)
        self._hidden.update(*(self._roots_of(net) for net in sorted(nets)))

    def _lookup(self, name: str) -> list[Decl]:
        if name not in self._named:
            self._named[name] = self._design.named(name)
        return self._named[name]

    def _nets_named(self, name: str, scope: str = "") -> set[str]:
        """The nets *name* of *scope*, or of any unit."""
        return {
            d.id for d in self._lookup(name) if d.kind in _NETS and (not scope or d.scope == scope)
        }

    def _in_scope(self, name: str, scope: str) -> list[Decl]:
        return [d for d in self._lookup(name) if d.scope == scope]

    def _doubts(self) -> tuple[bool, bool]:
        if self._uncertain is None:
            self._uncertain = self._design.uncertain()
        return self._uncertain

    def _shape(self, net: str, shared: bool) -> tuple[str, list[str]] | None:
        """``(scope, dimensions)`` of the net *net* when it is an array of single
        bits, declared once. *shared*: it stands for several instances' copies,
        whose places must agree, so a packed range must end at 0 or be known."""
        name = self._name_of(net)
        decls = [d for d in self._lookup(name) if d.id == net]
        if len(decls) != 1:
            return None
        decl = decls[0]
        if len(self._nets_named(name, decl.scope)) != 1:
            return None  # an `ifdef branch, or a generate block's own
        if decl.attrs.get("other_type"):
            return None  # a port of another type in a skipped `ifdef branch
        dims = self._dimensions(decl.attrs, decl, 0)
        if dims is None:
            return None
        if shared or decl.kind is NodeKind.PORT:
            for dim in dims:
                msb, colon, lsb = dim.partition(":")
                if colon and lsb.strip() != "0" and _NAME_RE.search(dim):
                    return None
        return decl.scope, dims

    def _dimensions(self, attrs: dict[str, Any], user: Decl, depth: int) -> list[str] | None:
        found = bit_dimensions(
            str(attrs.get("type_text") or ""), str(attrs.get("unpacked_dims") or "")
        )
        if found is None:
            return None
        dims, named = found
        if not named:
            return dims
        if depth >= _MAX_DEPTH:
            return None
        inner = self._typedef(named, user)
        if inner is None:
            return None
        below = self._dimensions(inner.attrs, inner, depth + 1)
        return None if below is None else dims + below

    def _typedef(self, named: str, user: Decl) -> Decl | None:
        """The one typedef the type *named* of *user* can be: no other type,
        class or type parameter of the design has the name, and it is declared
        in the same unit or file, or in a package."""
        package, _sep, name = named.rpartition("::")
        if not re.fullmatch(r"\w+", name) or not re.fullmatch(r"\w*", package):
            return None
        decls = [d for d in self._lookup(name) if d.kind is NodeKind.TYPEDEF]
        if len(decls) != 1 or any(d.kind in _OTHER_TYPES for d in self._lookup(name)):
            return None
        decl = decls[0]
        unit, _dot, last = user.scope.rpartition(".")
        units = [d for d in self._in_scope(last, unit) if d.kind in _UNITS]
        if not decl.attrs.get("type_text") or (
            user.scope
            and (len(units) != 1 or name in (units[0].attrs.get("type_parameters") or ()))
        ):
            return None
        if package:
            return decl if decl.scope == package else None
        if decl.scope == user.scope or (not decl.scope and decl.file == user.file):
            return decl
        return decl if self._in_package(decl) else None

    def _in_package(self, decl: Decl) -> bool:
        """Whether *decl* is of a package, and no package is missing that may
        hold another declaration of the name."""
        return not self._doubts()[1] and any(
            d.kind is NodeKind.PACKAGE and not d.attrs.get("unresolved")
            for d in self._lookup(decl.scope)
        )

    # -- constants ----------------------------------------------------------- #
    def _constant(self, scope: str, text: str, depth: int = 0) -> bool:
        return self._value(scope, text, depth) is not None

    def _value(self, scope: str, text: str, depth: int = 0) -> int | None:
        """The value of the constant expression *text* in the unit *scope*, the
        same in every instance of it; ``None`` when that is not known."""
        env: dict[str, int] = {}
        for name in set(_NAME_RE.findall(text)):
            value = self._parameter(scope, name, depth)
            if value is None:
                return None
            env[name] = value
        return eval_const_int(text, env)

    def _parameter(self, scope: str, name: str, depth: int) -> int | None:
        key = (scope, name)
        if key not in self._values:
            self._values[key] = None  # a default that reads itself has none
            if depth < _MAX_DEPTH:
                self._values[key] = self._parameter_value(scope, name, depth)
        return self._values[key]

    def _parameter_value(self, scope: str, name: str, depth: int) -> int | None:
        here = self._in_scope(name, scope)
        if not here:
            # A package's, when only one of the design has the name.
            decls = [d for d in self._lookup(name) if d.scope]
            packaged = [d for d in decls if d.kind is NodeKind.PARAMETER and self._in_package(d)]
            if len(packaged) != 1 or any(not d.scope for d in self._lookup(name)):
                return None
            decl = packaged[0]
            return self._default(decl, depth)
        if len(here) != 1 or here[0].kind is not NodeKind.PARAMETER:
            return None
        decl = here[0]
        if decl.attrs.get("is_localparam") or self._in_package(decl):
            return self._default(decl, depth)
        if self._doubts()[0]:
            return None
        values: set[int | None] = set()
        instances = self._design.overrides(scope)
        for entries in instances:
            if any(len(e) != 2 or e[0] is None for e in entries):
                return None  # by position, or in a skipped `ifdef branch
            given = [str(e[1]) for e in entries if e[0] == name]
            if len(given) > 1 or (given and _NAME_RE.search(given[0])):
                return None
            values.add(eval_const_int(given[0]) if given else self._default(decl, depth))
        if not instances:
            values.add(self._default(decl, depth))
        return values.pop() if len(values) == 1 else None

    def _default(self, decl: Decl, depth: int) -> int | None:
        default = decl.attrs.get("default")
        return None if default is None else self._value(decl.scope, str(default), depth + 1)
