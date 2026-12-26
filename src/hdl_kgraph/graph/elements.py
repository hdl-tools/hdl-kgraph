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
  a variable or generate index and a VHDL process are other reads. A select on a
  port connection (``.d(q[1])``) reads the elements that it names (#570);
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

A read that ends in the enable of a clock gate reaches the clock that is gated
(#625): the capture clock only when that is the one, or one of the two is made
of the other as far as the graph shows (:meth:`ElementReads._apart`). Any other
clock a read ends in may be the capture clock's, and counts.

Anything else stays as wide as the register. Shared by the NetworkX and SQL
paths, which differ only in how they look the design up (:class:`Design`).
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Container, Iterable, Mapping
from dataclasses import dataclass, field
from itertools import product
from types import MappingProxyType
from typing import Any, Protocol

from hdl_kgraph.graph.const_expr import based_literals, eval_const_int, may_wrap, split_array_dims
from hdl_kgraph.graph.layout import Layout
from hdl_kgraph.graph.selects import range_bounds
from hdl_kgraph.names import vhdl_name
from hdl_kgraph.parser.positional import covers_every_compile, is_skipped, read_branches
from hdl_kgraph.schema import Language, NodeKind

_NAME_RE = re.compile(r"(?<![\w$'])[A-Za-z_]\w*")
#: Separates the parts of the process id of a port expression
#: (:mod:`~hdl_kgraph.graph.port_expressions`): instance, port, ``i`` or ``o`` for an
#: output, text and copy.
EXPR_SEP = "\x1c"

#: A name of an expression with the package it is said to be of (``pk::K``).
_ITEM_RE = re.compile(r"(?<![\w$'])(?<!::)(?:(?:\$unit|[A-Za-z_]\w*)::)?[A-Za-z_]\w*")
#: ``@`` and a file: the scope of what its ``$unit`` holds.
_FILE_SCOPE = "@"
#: ``pk::K``, the same in every scope.
_PACKAGE_ITEM_RE = re.compile(r"(?<![\w$'])(?<!::)[A-Za-z_]\w*::[A-Za-z_]\w*")
_CONSTANTS = frozenset({NodeKind.PARAMETER, NodeKind.ENUM_MEMBER})
#: Words of a declared type that say nothing about its width.
_MODIFIERS = frozenset(
    {"input", "output", "inout", "ref", "var", "signed", "unsigned"}
    | {"wire", "tri", "wand", "wor", "uwire", "tri0", "tri1", "trireg", "triand", "trior"}
)
_ONE_BIT = frozenset({"logic", "reg", "bit"})
#: Integer types: a vector without a written range, and that range.
_VECTORS = {
    "byte": "7:0",
    "shortint": "15:0",
    "int": "31:0",
    "integer": "31:0",
    "longint": "63:0",
}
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
#: Values of the parameters in one expression that are tried.
_MAX_CHOICES = 64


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
    #: The file it is compiled with, another one than :attr:`file` in a header.
    unit: str = ""

    def beside(self, other: Decl) -> bool:
        """Whether *other* is declared in the same generate block of the same
        unit (#476)."""
        return self.scope == other.scope and (self.attrs.get("blocks") == other.attrs.get("blocks"))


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
    cut: bool = False  # of an instance that lost an `ifdef branch (#664)
    loop: bool = False  # the net is the variable of a generate loop around it (#812)


class Design(Protocol):
    """What :class:`ElementReads` looks up in the linked design."""

    def named(self, name: str) -> list[Decl]:
        """Every declaration called *name*."""

    def imports(self, scope: str) -> list[tuple[str, str]]:
        """``(package, symbol)`` of each import in the unit or file with the id
        *scope*; ``*`` for all symbols."""

    def uses(self, unit: str) -> list[tuple[str, str]]:
        """``(package, symbol)``, the first by its id, of each ``use`` clause of the VHDL
        unit with the id *unit*; ``all`` for all symbols."""

    def architectures(self, entity: str) -> list[Decl]:
        """The architectures of the VHDL entity *entity*."""

    def overrides(self, unit: str) -> list[list[Any]]:
        """Per instance of the design unit *unit* (its dotted path), the
        ``param_overrides``; an elaborated copy of one is none."""

    def parameters(self, unit: str) -> Iterable[tuple[str, dict[str, Any]]]:
        """``(name, attrs)`` of the parameters of the design unit *unit*."""

    def instances(self, unit: str) -> Iterable[str]:
        """The instances of the design unit *unit*, no elaborated copy."""

    def port_reads(self) -> Iterable[PortRead]: ...

    def odd_connections(self) -> Iterable[tuple[str, str]]:
        """``(scope, expression)`` of the connections that carry no data flow:
        to a black box, to no port at all, to a port without a direction, and
        those of a ``bind`` at file scope (scope ``""``). ``.*`` for all nets of
        the scope."""

    def connections(self) -> Iterable[tuple[str, str, Any]]:
        """``(instance, port, expression)`` of every port connection."""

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
    node_id: str,
    kind: str,
    name: str,
    qualified: str,
    file: str,
    language: str,
    attrs: Any,
    unit: str,
) -> Decl:
    """The :class:`Decl` of one node's columns."""
    scope = decl_scope(qualified, name)
    return Decl(node_id, NodeKind(kind), name, scope, file, Language(language), attrs, unit)


def is_cut(attrs: Mapping[str, Any]) -> bool:
    """Whether the graph lacks a part of the declaration, process or instance with *attrs*
    that a compile without defines may read (#664). It does not for ``"macro"``."""
    return attrs.get("cut") not in (None, "macro")


def overrides_of(held: Iterable[Any] | None, cut: Any) -> list[Any]:
    """The ``param_overrides`` *held* of an instance. One that lost an `ifdef branch
    (*cut*, #664) has a value more that is not known, as that of no parameter's place."""
    return [*(held or ()), *([[None, "", ""]] if cut else ())]


def port_read_from(
    inst: str,
    formal: str,
    net: str,
    net_name: str,
    expr: Any,
    select: Any,
    array: Any,
    cut: Any,
    loops: Any,
) -> PortRead:
    """The :class:`PortRead` of one edge's columns."""
    text = str(expr or "").strip()
    loop = net.startswith("unresolved:") and net_name in (loops or ())
    fixed = select == "static"
    return PortRead(
        inst, formal, net, net_name, text, fixed, bool(array), is_cut({"cut": cut}), loop
    )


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
    """The dimensions of a declaration in the order in which a select gives them
    (the unpacked ones first), and the type name they multiply (``""`` when that is a
    single bit); ``None`` for a type not understood."""
    if vector := _VHDL_VECTOR_RE.fullmatch(type_text.strip()):  # #574
        return [f"{vector['left']}:{vector['right']}"], ""
    at = type_text.find("[")
    words = (type_text if at < 0 else type_text[:at]).split()
    dims: list[str] = []
    for text in (unpacked, type_text[at:] if at >= 0 else ""):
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
        return [*dims, _VECTORS[words[0]]], ""
    return dims, words[0]


#: ``(net id as read, index texts)``.
_Element = tuple[str, tuple[str, ...]]
#: A net on the way of a read: its alias root and, for a net of a gated clock
#: (#216), which has the root of the clock it is gated from, the gated clock.
_Net = tuple[str, str | None]


class Declarations:
    """What the declarations of the linked design say of a net's dimensions and of
    the value of a constant expression."""

    def __init__(self, design: Design, name_of: Callable[[str], str]) -> None:
        self._design = design
        self._name_of = name_of
        self._uncertain: tuple[bool, bool] | None = None
        self._named: dict[str, list[Decl]] = {}
        #: By scope, name and whether only the compile without defines counts.
        self._values: dict[tuple[str, str, bool], frozenset[int] | None] = {}
        self._places: dict[str, list[str]] = {}
        #: The parameters of :attr:`_values` that may have a value narrower than 32
        #: bits, from a literal with a size.
        self._sized: set[tuple[str, str]] = set()
        #: What the default of a VHDL generic can be, for one that knows its constants.
        self.vhdl_default: Callable[[Decl, str], frozenset[int] | None] | None = None

    def lookup(self, name: str) -> list[Decl]:
        if name not in self._named:
            self._named[name] = self._design.named(name)
        return self._named[name]

    def is_alone(self, decl: Decl) -> bool:
        """Whether the generate block of the net *decl*, or its unit, has no other net of
        the name. The architectures of many entities may be called ``rtl``, those of one
        file as well: each has nets of its own (#664)."""
        same = [d for d in self.lookup(decl.name) if d.kind in _NETS and d.beside(decl)]
        if decl.language is not Language.VHDL:
            return len(same) == 1
        here = [d for d in same if d.file == decl.file]
        units = [d for d in self.lookup(decl.scope) if d.kind is NodeKind.ARCHITECTURE]
        return len(here) <= max(1, len([unit for unit in units if unit.file == decl.file]))

    def _nets_named(self, name: str, scope: str = "") -> set[str]:
        """The nets *name* of *scope*, or of any unit."""
        return {
            d.id for d in self.lookup(name) if d.kind in _NETS and (not scope or d.scope == scope)
        }

    def _in_scope(self, name: str, scope: str) -> list[Decl]:
        return [d for d in self.lookup(name) if d.scope == scope]

    def _doubts(self) -> tuple[bool, bool]:
        if self._uncertain is None:
            self._uncertain = self._design.uncertain()
        return self._uncertain

    def shape(self, net: str, shared: bool, by_block: bool = False) -> tuple[str, list[str]] | None:
        """``(scope, dimensions)`` of the net *net* when it is an array of single
        bits, declared once. *shared*: it stands for several instances' copies,
        whose places must agree, so a packed range must end at 0 or be known.
        *by_block*: a net of the name in another generate block does not count, for
        a caller that tells nets apart by their id and not by their name."""
        name = self._name_of(net)
        decls = [d for d in self.lookup(name) if d.id == net]
        if len(decls) != 1:
            return None
        decl = decls[0]
        if len(self._nets_named(name, decl.scope)) != 1 and not (by_block and self.is_alone(decl)):
            return None  # an `ifdef branch, or a generate block's own
        if decl.attrs.get("other_type"):
            return None  # a port of another type in a skipped `ifdef branch
        dims = self._dimensions(decl.attrs, decl, 0)
        if dims is None:
            return None
        if shared or (decl.kind is NodeKind.PORT and not by_block):
            for dim in dims:
                _msb, colon, lsb = range_bounds(f"[{dim}]")
                if colon and lsb.strip() != "0" and _NAME_RE.search(dim):
                    return None
        return decl.scope, dims

    def _dimensions(self, attrs: dict[str, Any], user: Decl, depth: int) -> list[str] | None:
        if is_cut(attrs):
            return None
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

    def is_fixed(self, decl: Decl) -> bool:
        """Whether the graph holds what every compile reads of the type of *decl*: no
        `ifdef branch and no macro with another text gives it another width (#664)."""
        for _ in range(_MAX_DEPTH):
            if decl.attrs.get("cut"):
                return False
            found = bit_dimensions(
                str(decl.attrs.get("type_text") or ""), str(decl.attrs.get("unpacked_dims") or "")
            )
            inner = self._typedef(found[1], decl) if found is not None and found[1] else None
            if inner is None:
                return True
            decl = inner
        return False

    def _typedef(self, named: str, user: Decl, kind: NodeKind = NodeKind.TYPEDEF) -> Decl | None:
        """The one typedef (or type of another *kind*) the type *named* of *user* can
        be: no other type, class or type parameter of the design has the name, and it is
        declared in the same unit or file, or in a package."""
        package, _sep, name = named.rpartition("::")
        if not re.fullmatch(r"\w+", name) or not re.fullmatch(r"\w*", package):
            return None
        decls = [d for d in self.lookup(name) if d.kind is kind]
        others = (d for d in self.lookup(name) if not d.attrs.get("is_type"))  # see below
        if len(decls) != 1 or any(
            d.kind in (*_OTHER_TYPES, NodeKind.TYPEDEF) and d.kind is not kind for d in others
        ):
            return None
        decl = decls[0]
        unit, _dot, last = user.scope.rpartition(".")
        units = [d for d in self._in_scope(last, unit) if d.kind in _UNITS]
        if (kind is NodeKind.TYPEDEF and not decl.attrs.get("type_text")) or (
            user.scope
            and (len(units) != 1 or name in (units[0].attrs.get("type_parameters") or ()))
        ):
            return None
        if package:
            return decl if decl.scope == package else None
        if decl.scope == user.scope or (not decl.scope and decl.file == user.file):
            return decl
        return decl if self._in_package(decl) else None

    def struct(self, net: str) -> str | None:
        """The ``typedef struct`` that is the type of the net *net*, by its id; ``None``
        for any other type, an array of structs included."""
        decls = [d for d in self.lookup(self._name_of(net)) if d.id == net]
        if len(decls) != 1 or decls[0].attrs.get("other_type") or is_cut(decls[0].attrs):
            return None
        attrs = decls[0].attrs
        if attrs.get("members"):  # declared in place: no other net is of this type
            return None
        dims, named = bit_dimensions(
            str(attrs.get("type_text") or ""), str(attrs.get("unpacked_dims") or "")
        ) or ([], "")
        found = self._typedef(named, decls[0], NodeKind.STRUCT) if named and not dims else None
        if found is None or is_cut(found.attrs) or found.attrs.get("fields") != "struct":
            return None
        return found.id

    def layout(self, net: str) -> Layout | None:
        """How the bits of the net *net* lie, of a ``typedef struct`` (:meth:`struct`) or
        of a ``struct`` declared in place."""
        held = [d for d in self.lookup(self._name_of(net)) if d.id == net]
        if len(held) == 1 and held[0].attrs.get("members"):
            attrs = held[0].attrs
            if attrs.get("other_type") or is_cut(attrs):
                return None
            unpacked = str(attrs.get("unpacked_dims") or "")
            return self._in_place(str(attrs["type_text"]), unpacked, attrs["members"], held[0], 0)
        if self.struct(net) is None:
            return None
        decl = held[0]
        return self._layout_of(str(decl.attrs.get("type_text") or ""), "", decl, 0)

    def _fields(self, struct: Decl, depth: int) -> tuple[tuple[str, Layout], ...] | None:
        """The members of *struct*, those with the lowest bits first; ``None`` when the
        width of one is not known, or not the same in every compile (#765)."""
        members = struct.attrs.get("members")
        if not members or struct.attrs.get("cut") or struct.attrs.get("fields") != "struct":
            return None
        return self._members_of(members, struct, depth)

    def _members_of(
        self, members: list[Any], user: Decl, depth: int
    ) -> tuple[tuple[str, Layout], ...] | None:
        """The *members* of a ``struct`` that *user* is or has, as :meth:`_fields`."""
        out: list[tuple[str, Layout]] = []
        for name, type_text, dims, *inner in reversed(members):
            if inner:
                held = self._in_place(type_text, dims, inner[0], user, depth)
            else:
                held = self._layout_of(type_text, dims, user, depth)
            if held is None or not name:
                return None
            out.append((name, held))
        return tuple(out)

    def _in_place(
        self, type_text: str, unpacked: str, members: list[Any], user: Decl, depth: int
    ) -> Layout | None:
        """The layout of what is declared with ``struct packed {...} [1:0]``."""
        outer = self._layout_of(type_text.rpartition("}")[2], unpacked, user, depth + 1)
        if outer is None or outer.fields is not None:
            return None
        fields = self._members_of(members, user, depth + 1)
        return None if fields is None else Layout(outer.dims, fields)

    def _layout_of(self, type_text: str, unpacked: str, user: Decl, depth: int) -> Layout | None:
        """The layout of what *user* declares with this type."""
        found = bit_dimensions(type_text, unpacked)
        if found is None or depth >= _MAX_DEPTH:
            return None
        ranges = [self._bounds(user.scope, text) for text in found[0]]
        dims = tuple(held for held in ranges if held is not None)
        if len(dims) != len(ranges):
            return None
        if not found[1]:
            return Layout(dims)
        if inner := self._typedef(found[1], user):
            if inner.attrs.get("cut"):
                return None
            below = self._layout_of(
                str(inner.attrs.get("type_text") or ""),
                str(inner.attrs.get("unpacked_dims") or ""),
                inner,
                depth + 1,
            )
            return None if below is None else Layout(dims + below.dims, below.fields)
        struct = self._typedef(found[1], user, NodeKind.STRUCT)
        fields = self._fields(struct, depth + 1) if struct is not None else None
        return None if fields is None else Layout(dims, fields)

    def _bounds(self, scope: str, text: str) -> tuple[int, int] | None:
        """``(left, right)`` of a dimension of *scope*: ``[4]`` is ``[0:3]``."""
        left, _op, right = range_bounds(f"[{text}]")
        ends = [self.values(scope, end) for end in ((left, right) if right else (left,))]
        if any(end is None or len(end) != 1 for end in ends):
            return None
        found = [next(iter(end)) for end in ends if end]
        return (found[0], found[1]) if right else (0, found[0] - 1)

    def is_package(self, scope: str) -> bool:
        """Whether a package of the design has the name *scope*."""
        return any(d.kind is NodeKind.PACKAGE for d in self.lookup(scope))

    def _in_package(self, decl: Decl) -> bool:
        """Whether *decl* is of a package, and no package is missing that may
        hold another declaration of the name."""
        return not self._doubts()[1] and any(
            d.kind is NodeKind.PACKAGE and not d.attrs.get("unresolved")
            for d in self.lookup(decl.scope)
        )

    # -- constants ----------------------------------------------------------- #
    def value(self, scope: str, text: str) -> int | None:
        """The value of the constant expression *text* in the unit *scope*, the
        same in every instance of it in the compile without defines (#539); ``None``
        when that is not known."""
        found = self.values(scope, text, selected=True)
        return next(iter(found)) if found is not None and len(found) == 1 else None

    def values(
        self, scope: str, text: str, depth: int = 0, selected: bool = False
    ) -> frozenset[int] | None:
        """The values the constant expression *text* has in the instances of the
        unit *scope*, and maybe others; ``None`` when they are not known. In any
        compile (#760), or with *selected* in the one without defines."""
        names = sorted(set(_ITEM_RE.findall(text)))
        choices: list[frozenset[int]] = []
        total = 1
        for name in names:
            held = self._parameter(scope, name, depth, selected)
            if held is None:
                return None
            choices.append(held)
            total *= len(held)
        if total > _MAX_CHOICES:
            return None
        plain = {name: f"x{at}" for at, name in enumerate(names)}
        text = _ITEM_RE.sub(lambda name: plain[name[0]], text)
        if may_wrap(text, any((scope, name) in self._sized for name in names)):
            return None
        found = {
            eval_const_int(text, dict(zip(plain.values(), each, strict=True)))
            for each in product(*choices)
        }
        known = frozenset(value for value in found if value is not None)
        return known if len(known) == len(found) else None

    def choices(self, scope: str, name: str, texts: Iterable[str]) -> list[int]:
        """The values of the parameter *name* of the unit *scope* where its instances
        give it several (#753), for the selects *texts*. None of a parameter with a size
        of its own (``2'd3``) in more than ``[K]``, where a number in its place would not
        wrap as it does."""
        found = self.values(scope, name)
        if found is None or len(found) < 2:
            return []
        if (scope, name) in self._sized and any(
            name in _NAME_RE.findall(text.replace(f"[{name}]", "")) for text in texts
        ):
            return []
        return sorted(found)

    def _parameter(
        self, scope: str, name: str, depth: int, selected: bool
    ) -> frozenset[int] | None:
        key = (scope, name, selected)
        if key not in self._values:
            self._values[key] = None  # a default that reads itself has none
            if depth < _MAX_DEPTH:
                self._values[key] = self._parameter_value(scope, name, depth, selected)
        return self._values[key]

    def _parameter_value(
        self, scope: str, name: str, depth: int, selected: bool
    ) -> frozenset[int] | None:
        key = (scope, name)
        here = self._held_by(scope, name)
        if not here:
            outside = self._from_outside(scope, name)
            if outside is None or len(outside) > 1:
                return None
            if outside:
                return self._default(outside[0], depth, key, selected)
            # A package's, when only one of the design has the name.
            decls = [d for d in self.lookup(name) if d.scope]
            packaged = [d for d in decls if d.kind is NodeKind.PARAMETER and self._in_package(d)]
            if len(packaged) != 1 or any(not d.scope for d in self.lookup(name)):
                return None
            return self._default(packaged[0], depth, key, selected)
        if len(here) != 1 or here[0].kind not in _CONSTANTS:
            return None
        decl = here[0]
        if (
            decl.attrs.get("is_localparam")
            or decl.kind is NodeKind.ENUM_MEMBER
            or scope[:1] == _FILE_SCOPE
            or self._in_package(decl)
        ):
            return self._default(decl, depth, key, selected)
        if self._doubts()[0]:
            return None
        values: set[int] = set()
        instances = self._design.overrides(scope)
        for entries in instances:
            if decl.language is not Language.VHDL:
                entries = self._by_name(scope, entries)
            if any(e[0] is None for e in entries):
                return None  # by a position that is not known
            given = [e for e in entries if e[0] == name]
            if selected:
                given = [e for e in given if self._counts(e, decl)]
            held_in = [read_branches(e[2]) if len(e) > 2 else () for e in given]
            if len(given) > 1 and (selected or held_in.count(()) > 1):
                return None
            for text in (str(e[1]) for e in given):
                if decl.language is Language.VHDL:
                    text = based_literals(text)
                if _NAME_RE.search(_PACKAGE_ITEM_RE.sub("", text)):
                    return None
                if "'" in text:
                    self._sized.add(key)
                held = self.values("", text, selected=selected)
                if held is None:
                    return None
                values |= held
            if not given or not (selected or covers_every_compile(held_in)):
                held = self._default(decl, depth, key, selected)
                if held is None:
                    return None
                values |= held
        return frozenset(values) if instances else self._default(decl, depth, key, selected)

    def _by_name(self, scope: str, entries: list[Any]) -> list[Any]:
        """The overrides *entries* of an instance of the unit *scope* with the names of
        those by position (#586), if no `ifdef branch declares one of the parameters
        or holds one of the overrides."""
        placed = [e for e in entries if e[0] is None]
        if not placed or any(len(e) > 2 for e in placed):
            return entries
        if scope not in self._places:
            held = [
                (attrs["index"], name, attrs.get("branches"))
                for name, attrs in self._design.parameters(scope)
                if attrs.get("index") is not None and not attrs.get("is_localparam")
            ]
            known = not any(branches for _index, _name, branches in held)
            self._places[scope] = [name for _index, name, _b in sorted(held)] if known else []
        places = self._places[scope]
        return [
            [places[at], *e[1:]] if e[0] is None and at < len(places) else e
            for at, e in enumerate(entries)
        ]

    @staticmethod
    def _counts(entry: list[Any], decl: Decl) -> bool:
        """Whether the override *entry* gives the parameter *decl* its value: one of a
        skipped `ifdef branch does so only if the parameter is of one, too (#539)."""
        skipped = len(entry) > 2 and is_skipped(read_branches(entry[2]))
        return not skipped or bool(decl.attrs.get("conditional"))

    # -- constants of packages and of $unit (#587) ------------------------------ #
    @staticmethod
    def _home(decl: Decl) -> str:
        """The scope that the text of the constant *decl* is read in."""
        scope = decl.scope
        if decl.kind is NodeKind.ENUM_MEMBER:
            scope = scope.rpartition(".")[0]
        return scope or f"{_FILE_SCOPE}{decl.unit}"

    def _held_by(self, scope: str, name: str) -> list[Decl]:
        """What the unit *scope* declares under *name*, the members of its enums too."""
        return [
            d
            for d in self.lookup(name)
            if d.scope == scope
            or (d.kind is NodeKind.ENUM_MEMBER or scope[:1] == _FILE_SCOPE)
            and d.language is not Language.VHDL
            and self._home(d) == scope
        ]

    def _from_outside(self, scope: str, name: str) -> list[Decl] | None:
        """What *name*, which *scope* does not declare, means there: an item of the
        package it is said to be of, else of one that is imported, or one of ``$unit``.
        The innermost scope decides, an import of the name before one of all. ``None``
        when that is not known, ``[]`` when nothing has the name."""
        package, _sep, item = name.rpartition("::")
        if package and package != "$unit":
            return self._item(package, item)
        if scope[:1] == _FILE_SCOPE:
            if package:
                return self._held_by(scope, item)
            return self._imported(f"file:{scope[1:]}", name)
        path, _dot, last = scope.rpartition(".")
        units = [d for d in self._in_scope(last, path) if d.kind in _UNITS]
        found: dict[str, Decl] = {}
        for unit in units:
            held = self._seen_in_unit(unit, item, bool(package))
            if held is None or (found and set(found) != {d.id for d in held}):
                return None
            found = {d.id: d for d in held}
        return list(found.values())

    def _seen_in_unit(self, unit: Decl, name: str, of_file: bool) -> list[Decl] | None:
        """:meth:`_from_outside` for one *unit*, or ``$unit::name`` in it."""
        above: Decl | None = unit
        while above is not None and not of_file:
            found = self._imported(above.id, name)
            if found is None or found:
                return found
            path, _dot, last = above.scope.rpartition(".")
            above = next((d for d in self._in_scope(last, path) if d.kind in _UNITS), None)
            if above is not None and (held := self._held_by(self._path(above), name)):
                return held
        file = f"{_FILE_SCOPE}{unit.unit}"
        return self._held_by(file, name) or (
            [] if of_file else self._imported(f"file:{unit.unit}", name)
        )

    @staticmethod
    def _path(unit: Decl) -> str:
        return f"{unit.scope}.{unit.name}" if unit.scope else unit.name

    def _imported(self, scope: str, name: str) -> list[Decl] | None:
        """What the imports of the unit or file with the id *scope* have under *name*."""
        imports = self._design.imports(scope)
        for wanted in (name, "*"):
            found: dict[str, Decl] = {}
            missing = False
            for package in sorted({package for package, symbol in imports if symbol == wanted}):
                items = self._item(package, name)
                missing = missing or items is None
                found.update((d.id, d) for d in items or ())
            if found or missing:
                return list(found.values()) or None
        return []

    def _item(
        self, package: str, name: str, seen: frozenset[str] = frozenset()
    ) -> list[Decl] | None:
        """What *package* has under *name*: its own, else what it exports; ``None``
        when it is not in the design."""
        packages = [
            d
            for d in self.lookup(package)
            if d.kind is NodeKind.PACKAGE and not d.attrs.get("unresolved")
        ]
        if not packages:
            return None
        if (own := self._held_by(package, name)) or package in seen:
            return own
        found: dict[str, Decl] = {}
        for other, symbol in [e for d in packages for e in d.attrs.get("exports") or ()]:
            if symbol in ("*", name):
                items = self._item(other, name, seen | {package})
                if items is None:
                    return None
                found.update((d.id, d) for d in items)
        return list(found.values())

    def _default(
        self, decl: Decl, depth: int, key: tuple[str, str], selected: bool
    ) -> frozenset[int] | None:
        """The values of the default of *decl*, the constant *key* reads."""
        default = decl.attrs.get("default")
        if default is None or decl.kind not in _CONSTANTS:
            return None
        if is_cut(decl.attrs) or (decl.attrs.get("cut") and not selected):
            return None
        if decl.language is Language.VHDL and self.vhdl_default is not None:
            return self.vhdl_default(decl, str(default))
        scope = self._home(decl)
        found = self.values(scope, str(default), depth + 1, selected)
        names = _ITEM_RE.findall(str(default))
        if (
            "'" in str(default)
            or decl.kind is NodeKind.ENUM_MEMBER  # of the width of its enum
            or any((scope, name) in self._sized for name in names)
        ):
            self._sized.add(key)
        return found


def is_output(expression: str) -> bool:
    """Whether the process *expression* stands for one on an output port."""
    return expression.split(EXPR_SEP)[2] == "o"


class ElementReads(Declarations):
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
        gate_of: Callable[[str], str | None] = lambda net: None,
        gates_of: Callable[[str], Iterable[str]] = lambda net: (),
        members: Callable[[], Mapping[str, Iterable[str]]] = dict,
        gates: Mapping[str, Iterable[tuple[str, frozenset[str]]]] = MappingProxyType({}),
        masters: Mapping[str, Iterable[str | None]] = MappingProxyType({}),
        selects: Callable[[str], Container[str]] = lambda proc: (),
    ) -> None:
        super().__init__(design, name_of)
        self._ix = index
        self._base = base_id
        self._find = find
        self._roots_of = roots_of
        #: ``(alias root, instance)`` of each copy of a net, ``""`` for one that
        #: stands for all instances.
        self._copies = copies
        self._pairs = pairs
        #: Nets a port reads an element of over no link (``select_links``).
        self._dropped = dropped
        self._same_clock = same_clock
        #: The gated clock a net (as analysed) or the copies of one (real id)
        #: are nets of, if any.
        self._gate_of = gate_of
        self._gates_of = gates_of
        #: alias root -> the nets under it, when there are several.
        self._members = members
        #: process -> the gates in it: the net it drives and the terms, as roots.
        self._gates = gates
        #: alias root -> those of the nets SDC says the clock on it is generated
        #: from, ``None`` for one that is not known.
        self._masters = masters
        #: The names that select one of two values in a process (real id).
        self._selects = selects
        self._read_ports = False
        #: Nets read where the graph does not follow.
        self._hidden: set[str] = set()
        #: Those of them on a connection that carries no data flow.
        self._boxed: set[str] = set()
        #: The gated clocks with a hidden net.
        self._hidden_gates: set[str] = set()
        #: Nets a port of an instance array reads: its elements may each take
        #: another part. As with an instance of which an `ifdef branch is not read.
        self._split: set[str] = set()
        #: net -> the ports an expression on them reads it into, and back.
        self._flows: dict[_Net, set[_Net]] = defaultdict(set)
        self._feeds: dict[str, set[str]] = defaultdict(set)
        #: Some connection may read any net at all.
        self._lost = False
        self._clocks = {root for root, _conf in index.proc_domain.values()}.union(
            *index.ambiguous_roots.values()
        )
        self._arrived: dict[tuple[_Net, str, frozenset[str]], bool] = {}
        self._launch: frozenset[str] = frozenset()
        self._origins: dict[str, frozenset[str] | None] = {}
        self._instances: dict[str, set[str]] = {}
        #: port of an instance -> the instances that connect a net to it.
        self._bound: dict[str, set[str]] = defaultdict(set)
        self._constants: dict[str, set[str]] | None = None

    def one_bit(
        self,
        root: str,
        capture: str,
        element_of: Callable[[str, str], tuple[str, ...] | None],
    ) -> bool:
        """Whether all that crosses from the register *root* into the clock
        *capture* is one bit. *element_of* is the element a process (real id), or a
        connection to a part of a net (#570), reads of a net (real id), or ``None``
        for all of it."""
        self._follow_ports()
        if self._lost or root in self._hidden or root in self._split:
            return False
        self._launch = self._launches(root)
        if any(self._arrives(port, capture) for port in self._flows.get((root, None), ())):
            return False
        found: set[_Element] = set()
        copies: set[str] = set()
        for proc in self._ix.readers.get(root, ()):
            if not self._reaches(proc, capture):
                continue
            on_port = proc in self._ix.expressions or proc in self._ix.links
            reader = proc if on_port else self._base(proc)
            for net in {sig for r, _conf, sig in self._ix.reads.get(proc, ()) if r == root}:
                element = element_of(reader, self._base(net))
                if element is None:
                    return False
                found.add((self._base(net), element))
                copies.add(net)
        if not found:
            return False
        nets = {net for net, _element in found}
        shapes = {net: self.shape(net, len(copies) > 1) for net in nets}
        elements: set[tuple[int | None, ...]] = set()
        for net, element in found:
            shape = shapes[net]
            if shape is None or len(shape[1]) != len(element):
                return False
            elements.add(tuple(self.value(shape[0], text) for text in element))
        if len(elements) != 1 or None in next(iter(elements)):
            return False
        # Read under several names: the same place in the same shape.
        dims = {tuple(shape[1]) for shape in shapes.values() if shape is not None}
        return len(nets) == 1 or (
            len(dims) == 1 and not _NAME_RE.search(" ".join(next(iter(dims))))
        )

    def sees_all(self, root: str, capture: str) -> bool:
        """Whether the graph shows all that reads the register *root* on its way into the
        clock *capture* (#752): :meth:`one_bit` without the question which bits these
        readers take. No net on the way is read where the graph does not follow, by the
        elements of an instance array, by an expression on a port, as a clock, by a process
        on several clocks or on another clock that is declared the same."""
        self._follow_ports()
        if self._lost:
            return False
        self._launch = self._launches(root)
        seen, frontier = {root}, [root]
        while frontier:
            net = frontier.pop()
            if net in self._hidden or net in self._split or net in self._clocks:
                return False
            if any(self._arrives(port, capture) for port in self._flows.get((net, None), ())):
                return False
            for proc in self._ix.readers.get(net, ()):
                if not self._reaches(proc, capture):
                    continue
                if proc in self._ix.proc_domain:
                    if self._ix.proc_domain[proc][0] != capture:
                        return False  # another clock that is declared the same
                    continue
                onward = self._driven(proc)
                if proc in self._ix.ambiguous or self._is_opaque(proc):
                    return False
                if any(gate is not None for _net, gate in onward):
                    return False
                frontier += sorted({held for held, _gate in onward} - seen)
                seen.update(held for held, _gate in onward)
        return True

    def _is_opaque(self, proc: str) -> bool:
        """Whether *proc* is an expression on a port that may be more than a net, or nets
        side by side, that an output writes (``.q({w[1]})``, ``q => w(1)``, #812)."""
        if proc not in self._ix.expressions:
            return False
        facts = self._ix.expressions[proc]
        return not is_output(proc) or facts is None or not facts.assigns

    def _launches(self, root: str) -> frozenset[str]:
        """The clocks that the net *root* is written on."""
        return frozenset(
            self._ix.proc_domain[p][0]
            for p in self._ix.drivers.get(root, ())
            if p in self._ix.proc_domain
        )

    def is_bit(self, net: str, element: tuple[str, ...]) -> bool:
        """Whether the element *element* of the net *net* (real id) is one bit."""
        shape = self.shape(net, False)
        return shape is not None and len(shape[1]) == len(element)

    def _reaches(self, proc: str, capture: str) -> bool:
        """Whether what *proc* reads can end in a register of *capture*,
        through any amount of unclocked processes and port connections."""
        domain = self._ix.proc_domain.get(proc)
        if domain is not None:
            return self._same_clock(domain[0], capture)
        if proc in self._ix.ambiguous:
            clocks = self._ix.ambiguous_roots.get(proc, ())
            return any(self._same_clock(clock, capture) for clock in clocks)
        return any(self._arrives(net, capture) for net in self._driven(proc))

    def _driven(self, proc: str) -> set[_Net]:
        """The nets *proc* drives."""
        return {(root, self._gate_of(net)) for root, _c, net in self._ix.drives.get(proc, ())}

    def _arrives(self, net: _Net, capture: str) -> bool:
        """:meth:`_reaches` for what the net *net* carries. A net that is a clock
        counts, whichever clock it is, but for a gated clock (#625): its enable
        acts in the clock it is gated from, and what reads the gated clock as
        data is followed."""
        key = (net, capture, self._launch)
        if key in self._arrived:
            return self._arrived[key]
        seen, frontier = {net}, [net]
        found = False
        while frontier and not found:
            at = frontier.pop()
            root, gate = at
            if gate is not None:
                if gate in self._hidden_gates or not self._apart(root, capture):
                    found = True
                    break
            elif root in self._hidden or (
                root in self._clocks and not self._gates_apart(root, {r for r, _g in seen}, capture)
            ):
                found = True
                break
            onward = set(self._flows.get(at, ()))
            for reader in self._ix.readers.get(root, ()):
                if gate is not None and not any(
                    self._gate_of(read) == gate
                    for held, _c, read in self._ix.reads.get(reader, ())
                    if held == root
                ):
                    continue  # reads the clock it is gated from, or a sibling
                if reader in self._ix.proc_domain or reader in self._ix.ambiguous:
                    found = found or self._reaches(reader, capture)
                else:
                    onward |= self._driven(reader)
            frontier += sorted(onward - seen, key=str)
            seen |= onward
        self._arrived[key] = found
        return found

    def _apart(self, clock: str, capture: str) -> bool:
        """Whether what the clock *clock* does stays out of the clock *capture*
        for certain (#625): both are known down to what they are made of
        (:meth:`_made_of`), neither is made of the other, and they have no
        origin in common. The last is no condition for the clock that launches
        the crossing: were the two one clock, there would be none."""
        if self._same_clock(clock, capture):
            return False
        ours, theirs = self._made_of(clock), self._made_of(capture)
        if ours is None or theirs is None:
            return False
        if clock in self._launch:
            return not any(
                self._same_clock(a, b)
                for made, itself in ((ours, capture), (theirs, clock))
                for a in made
                for b in self._itself(itself)
            )
        return not any(self._same_clock(a, b) for a in ours for b in theirs)

    def _gates_apart(self, clock: str, before: set[str], capture: str) -> bool:
        """:meth:`_apart` for a clock that is no gated clock as the clock it would
        be gated from clocks nothing else: each of its drivers is a gate of the
        nets of *before*, the way here, and of one input of the design."""
        terms: set[str] = set()
        for proc in self._ix.drivers.get(clock, ()):
            gates = [held for lhs, held in self._gates.get(proc, ()) if lhs == clock]
            if not gates or any(held <= before for held in gates):
                return False
            terms.update(*(held - before for held in gates))
        if len(terms) != 1 or clock in (self._made_of(capture) or {clock}):
            return False
        (source,) = terms
        return not self._ix.drivers.get(source) and self._apart(source, capture)

    def _made_of(self, clock: str) -> frozenset[str] | None:
        """The nets *clock* is made of, itself included: back through unclocked
        processes (a mux, a pass-through), and through a register (a divider) to
        its clock, or as SDC says of a generated clock. ``None`` when the graph
        does not show what drives one of them (:meth:`_explained`)."""
        if clock not in self._origins:
            seen, frontier = {clock}, [clock]
            known = True
            while frontier and known:
                at = frontier.pop()
                masters = set(self._masters.get(at, ()))
                before = {net for net in masters if net} | self._feeds.get(at, set())
                driven: set[str] = set()
                for proc in self._ix.drivers.get(at, ()):
                    held = {
                        net
                        for root, _c, net in self._ix.drives.get(proc, ())
                        if root == at and self._gate_of(net) is None
                    }
                    if not held:
                        continue  # drives a clock gated from it
                    driven |= held
                    if proc in self._ix.proc_domain:
                        before.add(self._ix.proc_domain[proc][0])
                    elif proc in self._ix.ambiguous:
                        before.update(self._ix.ambiguous_roots.get(proc, ()))
                    else:
                        before |= self._passed(proc, at)
                known = None not in masters and self._explained(at, driven)
                frontier += sorted(before - seen)
                seen |= before
            self._origins[clock] = frozenset(seen) if known else None
        return self._origins[clock]

    def _itself(self, clock: str) -> set[str]:
        """*clock* and the nets it is a copy or the inverse of: back through
        unclocked processes and ports that read one net."""
        nets, at = {clock}, clock
        while True:
            before = set(self._feeds.get(at, ()))
            for proc in self._ix.drivers.get(at, ()):
                if proc in self._ix.proc_domain or proc in self._ix.ambiguous:
                    return nets
                before.update(root for root, _c, _s in self._ix.reads.get(proc, ()))
            if len(before) != 1 or before <= nets:
                return nets
            (at,) = before
            nets.add(at)

    def _passed(self, proc: str, net: str) -> set[str]:
        """What the unclocked process *proc* makes *net* of: all it reads, but not
        the select of a mux in an ``assign`` (``s ? a : b``) that is no clock, nor
        the enable of a gate that has a clock. One that reads *net* itself is a
        latch, and its select a clock."""
        terms = {t for lhs, held in self._gates.get(proc, ()) if lhs == net for t in held}
        if clocks := terms & self._ix.one_step_nets:
            return clocks
        reads = self._ix.reads.get(proc, ())
        roots = {root for root, _c, _s in reads}
        if (
            net in roots
            or proc in self._ix.links
            or proc in self._ix.expressions
            or not self._name_of(self._base(proc)).startswith("assign@")
        ):
            return roots
        selects = self._selects(self._base(proc))
        return {
            root
            for root, _c, held in reads
            if root in self._clocks or self._name_of(self._base(held)) not in selects
        }

    def _explained(self, root: str, driven: set[str]) -> bool:
        """Whether the graph shows what drives the net *root*, of which processes
        drive the names *driven*: these, or only the outside of the design, as an
        input of a unit without instances, or a constant on a port. Not when a
        name of it is a signal or an output nothing drives, an input that an
        instance leaves open or gives an element of a net over no link, or one
        that a black box may drive."""
        outside = inner = output = False
        for member in self._members().get(root, (root,)):
            if self._gate_of(member) is not None:
                continue
            net = self._base(member)
            decl = next((d for d in self.lookup(self._name_of(net)) if d.id == net), None)
            if decl is None:
                return False
            if decl.kind is not NodeKind.PORT or decl.attrs.get("direction") not in ("input", "in"):
                inner = inner or member not in driven
                output = output or (decl.kind is NodeKind.PORT and member in driven)
                continue
            instances = {inst for held, inst in self._copies(net) if held == root}
            if "" in instances:  # stands for all
                if decl.scope not in self._instances:
                    self._instances[decl.scope] = set(self._design.instances(decl.scope))
                instances = self._instances[decl.scope]
            tied = instances - self._bound.get(net, set())
            if tied and not tied <= self._tied().get(net, set()):
                return False
            outside = outside or bool(tied) or not instances
        if inner and not output:
            return False
        return bool(driven or root in self._feeds or outside) and (
            root not in self._boxed or not (driven or inner)
        )

    def _tied(self) -> dict[str, set[str]]:
        """Port of an instance -> the instances that tie it to a constant."""
        if self._constants is None:
            self._constants = defaultdict(set)
            for inst, port, expr in self._design.connections():
                if expr and not _NAME_RE.search(str(expr)):
                    self._constants[port].add(inst)
        return self._constants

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
            self._hidden_gates.update(self._gates_of(net))
        carried = {
            (net, port)
            for x in self._ix.expressions
            for net, _c, _s in self._ix.reads.get(x, ())
            for port, _c, _s in self._ix.drives.get(x, ())
        }
        linked = set(self._ix.links.values())
        for read in self._design.port_reads():
            if read.loop:
                continue
            if read.net.startswith("unresolved:"):  # a `bind` in another unit
                nets.update(self._nets_named(read.net_name))
                continue
            if read.cut:  # another compile may connect or read another element
                self._split.update(self._roots_of(read.net))
            if read.select:
                pairs = self._pairs(read.inst, read.formal, read.net)
                if all((self._find(net), self._find(port)) in linked for port, net in pairs):
                    self._bound[read.formal].add(read.inst)
                continue
            self._bound[read.formal].add(read.inst)
            if read.net_name not in (read.expr, vhdl_name(read.expr)):
                for formal, actual in self._pairs(read.inst, read.formal, read.net):
                    pair = self._find(actual), self._find(formal)
                    if pair not in carried:  # else judged as the reader it is
                        port = pair[1], self._gate_of(formal)
                        self._flows[pair[0], self._gate_of(actual)].add(port)
                        self._feeds[pair[1]].add(pair[0])
            elif read.arrayed:
                self._split.update(self._roots_of(read.net))
        boxed: set[str] = set()
        for scope, expr in sorted(set(self._design.odd_connections())):
            if expr == ALL_NETS and not scope:
                self._lost = True
            elif expr == ALL_NETS:
                boxed.update(self._design.nets(scope))
            for name in set(_NAME_RE.findall(expr)):
                boxed.update(self._nets_named(name, scope))
        self._boxed.update(*(self._roots_of(net) for net in sorted(boxed)))
        nets |= boxed
        self._hidden.update(self._find(net) for net in self._dropped)
        self._hidden_gates.update(gate for net in self._dropped if (gate := self._gate_of(net)))
        self._hidden_gates.update(*(self._gates_of(net) for net in sorted(nets)))
        self._hidden.update(*(self._roots_of(net) for net in sorted(nets)))
