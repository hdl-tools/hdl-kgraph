"""Nets that a unit names in another one (#571).

A hierarchical name is an implied port. ``p.q`` in ``top`` gets a net of its own in
``top``, called ``p.q`` as the facts of the processes know a net by its name. A
REFERS_TO edge ties it to ``q`` of the module of ``p`` and says through which instance
(``inst``, ``down``), as a connection ``.q(...)`` would. A path of several steps has
such a net in each unit on its way, and an upward name (``top.a_q``) one in each unit
it leaves. ``g.q`` of a generate block ``g`` is a net of the unit itself: its edge has
no instance, like that of ``pk::v`` (#573).

The edges are bindings of :func:`hdl_kgraph.graph.clocks.alias_bindings`, so the
analysis per instance and the SDC paths need nothing else.

``b.q`` of a port ``b`` of an interface type (#572) is a port ``b.q`` just as well: in
each instance it is ``bus.q`` for the connection ``.b(bus)``, a name of the unit around.

An external name of VHDL (``<<signal .tb.u.q : std_logic>>``) is the same, but says
where it starts: at the top level, or so many regions up. Nothing is searched for.

The names are looked up when all else is linked, as they follow the instances.

A constant index says which element is meant (#727). ``g[1].p.q`` is ``q`` of ``p`` in
that iteration only: the edge has the element (``elem``, ``[1]``), and the net has the
``inst_elements`` of ``p``, which the analysis takes one by one. ``g[1].r`` of a net that all
name by a constant index is a net of its own (``apart``). Any other index, as that of the
reader's own loop, means every element.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import product
from typing import TYPE_CHECKING, Any, NamedTuple

from hdl_kgraph.graph.const_expr import eval_const_int, may_wrap, split_array_dims
from hdl_kgraph.graph.selects import range_bounds, without_comments
from hdl_kgraph.ids import is_placeholder, package_net_id
from hdl_kgraph.names import (
    ExternalPath,
    HierStep,
    external_name,
    external_path,
    hier_name,
    hier_steps,
    vhdl_name,
)
from hdl_kgraph.parser.package_tasks import CALLED_KINDS
from hdl_kgraph.schema import (
    CONFIDENCE_AMBIGUOUS,
    CONFIDENCE_RESOLVED,
    EdgeKind,
    Language,
    Node,
    NodeKind,
)

if TYPE_CHECKING:
    from hdl_kgraph.graph.builder import _Linker

_NETS = (NodeKind.SIGNAL, NodeKind.PORT)
#: What gives nets of a unit another name.
_VIEWS = (NodeKind.MODPORT, NodeKind.CLOCKING_BLOCK)
_UNITS = (NodeKind.MODULE, NodeKind.PROGRAM, NodeKind.INTERFACE, NodeKind.ENTITY)
#: How many units a name is followed up through.
MAX_UP = 64
#: How many names a warning lists.
MAX_LISTED = 3
#: How many elements of an instance are told apart.
MAX_ELEMENTS = 64


_INDEX_RE = re.compile(r"[\[(]([^\[\]()]*)[\])]")
_WORD_RE = re.compile(r"(?<![\w$'])[A-Za-z_]\w*")
#: The elements of an instance: the index ranges, and the index tuples there are.
_Extent = tuple[tuple[tuple[int, int], ...], tuple[tuple[int, ...], ...]]

_NO_NET = "no such net in the design"
_FAR_CALL = (
    "a call, or a wait for a clocking block, through several instances, upwards or through "
    "a port of type `interface` is not followed"
)


class NamesElsewhere(Exception):
    """A reference to a net of another unit has to be resolved, which takes the
    whole design: the link of a part of it cannot (#571)."""


class _Found(NamedTuple):
    """A net that a name means in a unit, and through which instance of it."""

    net: str
    inst: str = ""
    member: bool = False  # the name goes on into a variable: ``s.a``
    #: Of which element of *inst*, or which iteration of the loops around *net*: ``[1]``,
    #: ``[1][*]``. Empty for all.
    elem: str = ""


@dataclass
class _Hits:
    nets: list[_Found] = field(default_factory=list)
    #: The generate blocks around the name that it was found from.
    blocks: tuple[int, ...] = ()
    #: The name means something that is no net: a parameter, a function.
    constant: bool = False
    #: The name starts at a parameter, a function or the like. The graph does not say in
    #: which block that is declared, so another one may be meant.
    stray: bool = False


def _labels(node: Node) -> list[str]:
    """The labels of the generate blocks around *node*, outermost first."""
    implicit = list(node.attrs.get("implicit_blocks") or ())
    out = []
    for at, scope in enumerate(node.attrs.get("generate") or ()):
        label = str(scope).removesuffix("[]")
        out.append(label or (str(implicit[at]) if at < len(implicit) else ""))
    return out


def _indices(selects: str) -> list[str]:
    """What stands in the selects ``[0][K]`` or ``(0)``; an empty list if they are
    anything else."""
    found = _INDEX_RE.findall(selects)
    return found if "".join(f"[{i}]" for i in found) == selects.translate(_BRACKETS) else []


_BRACKETS = str.maketrans("()", "[]")


def _is_loop(scope: object) -> bool:
    return str(scope).endswith("[]")


def _key(indices: Iterable[object]) -> str:
    """The element *indices* as a key; empty if none of them is known."""
    held = [str(i) for i in indices]
    known = any(i != "*" for i in held)
    return "".join(f"[{i}]" for i in held) if known else ""


def _said(name: str) -> str:
    """*name* as a warning says it: ``<<.tb.u.q>>`` for an external name."""
    if external_path(name) is None:
        return name
    return name[1:-1].replace("\\\\", "\\").replace("<<~", "<<")


class HierNames:
    """The hierarchical names of a linked design."""

    def __init__(self, linker: _Linker) -> None:
        self._linker = linker
        self._graph = linker.graph
        #: Unit -> the instances of it, and instance -> what it instantiates.
        self._instances: dict[str, list[str]] = defaultdict(list)
        self._targets: dict[str, list[str]] = defaultdict(list)
        self._bodies: dict[str, list[str]] = defaultdict(list)
        #: Architecture -> its entity.
        self._entities: dict[str, str] = {}
        for src, dst, data in self._graph.edges(data=True):
            if data["kind"] is EdgeKind.INSTANTIATES:
                self._instances[dst].append(src)
                self._targets[src].append(dst)
            elif data["kind"] is EdgeKind.IMPLEMENTS:
                self._bodies[dst].append(src)
                self._entities.setdefault(src, dst)
        #: ``(unit, name, blocks)`` -> the net that stands for it.
        self._nets: dict[tuple[str, str, tuple[int, ...]], str] = {}
        #: ``(unit, name)`` -> what :meth:`_above` found, and the units it looked into.
        self._up: dict[tuple[str, str], tuple[str | None, bool, set[str]]] = {}
        self._confidence: dict[str, float] = {}
        self._made: list[str] = []
        #: The names of the units looked into for the name at hand.
        self._through: set[str] = set()
        self._lost: dict[str, set[str]] = defaultdict(set)
        #: Design unit that the build does not have -> what names it, and that unit (#721).
        self._absent: dict[str, set[tuple[str, str]]] = defaultdict(set)
        self._lost_calls: dict[str, set[str]] = defaultdict(set)
        #: The subroutines of design units that use a net of theirs, and the clocking
        #: blocks, by name.
        self._subroutines: set[str] | None = None
        #: The nets that stand for one of an interface port: they are as good as ports.
        self._ported: set[str] = set()
        self._extents: dict[str, _Extent | None] = {}
        self._constants: dict[str, dict[str, int]] = {}
        self._givers: dict[str, set[str]] = {}
        #: The instances whose elements a port is connected to different things in.
        self._varied: set[str] = set()

    # -- the units ---------------------------------------------------------------

    def _node(self, node_id: str) -> Node:
        return self._linker.node_obj[node_id]

    def _entity(self, unit: str) -> str:
        """What is instantiated of *unit*: the entity of an architecture."""
        return self._entities.get(unit, unit)

    def _unit_name(self, unit: str) -> str:
        node = self._node(unit)
        return str(node.attrs.get("of_entity") or node.name)

    def _children(self, unit: str, name: str) -> list[Node]:
        """What *unit*, with each architecture of an entity or the entity of an
        architecture, declares as *name*."""
        self._through.add(self._unit_name(unit))
        found: dict[str, Node] = {}
        for body in dict.fromkeys((unit, self._entity(unit), *self._bodies.get(unit, ()))):
            vhdl = self._node(body).language is Language.VHDL
            wanted = vhdl_name(name) if vhdl else name
            for child in self._linker.children.get(body, ()):
                if (vhdl_name(child.name) if vhdl else child.name) == wanted and not is_placeholder(
                    child.attrs
                ):
                    found[child.id] = child
        return list(found.values())

    # -- elements (#727) -------------------------------------------------------------

    def _values(self, unit: str) -> dict[str, int]:
        """The parameters of *unit* that have one value wherever they stand in it."""
        if unit not in self._constants:
            env = dict(self._linker._unit_param_env(unit))
            count: dict[str, int] = defaultdict(int)
            for child in self._linker.children.get(unit, ()):
                if child.kind is NodeKind.PARAMETER:
                    count[child.name] += 2 if child.attrs.get("blocks") else 1
                loops = (child.attrs.get("loops") or {}).get("vars") or ()
                for var in (*loops, *(child.attrs.get("loop_vars") or ())):
                    count[str(var)] += 2
            hidden = self._node(unit).attrs.get("index_locals") or ()
            self._constants[unit] = {
                n: v for n, v in env.items() if count.get(n, 0) < 2 and n not in hidden
            }
        return self._constants[unit]

    def _depend(self, unit: str) -> None:
        """Note the units that may give a parameter of *unit* its value, for an ``update``."""
        if unit not in self._givers:
            found = self._givers[unit] = set()
            todo = [unit]
            while todo:
                each = self._entity(todo.pop())
                if any(not p.attrs.get("is_localparam") for p in self._linker._unit_params(each)):
                    for inst in self._instances.get(each, ()):
                        parent = self._linker._enclosing_unit_id(inst)
                        if parent is not None and self._unit_name(parent) not in found:
                            found.add(self._unit_name(parent))
                            todo.append(parent)
        self._through |= self._givers[unit]

    def _known(
        self, unit: str, steps: Sequence[HierStep], loops: Mapping[str, int] | None = None
    ) -> list[HierStep]:
        """*steps*, written in *unit*, with the numbers that their indices are. *loops*
        are the values of the genvars around them."""
        if all(i.isdigit() for step in steps for i in _indices(step.selects)):
            return list(steps)
        self._depend(unit)
        vhdl = self._node(unit).language is Language.VHDL
        env = {**self._values(unit), **(loops or {})}

        def number(text: str) -> str:
            value = None if may_wrap(text, vhdl) else eval_const_int(text, env, ci=vhdl)
            return text if value is None else str(value)

        out = []
        for step in steps:
            found = _indices(step.selects)
            left, right = step.selects[:1], step.selects[-1:]
            selects = "".join(f"{left}{number(i)}{right}" for i in found)
            out.append(step._replace(selects=selects or step.selects))
        return out

    def _extent(self, inst: str) -> _Extent | None:
        """The elements of the instance *inst*: the iterations of the loops around it, then
        its own. None without either, and if they are not known or too many."""
        if inst not in self._extents:
            self._extents[inst] = self._read_extent(inst)
        unit = self._linker._enclosing_unit_id(inst)
        if self._extents[inst] is not None and unit is not None:
            self._depend(unit)
        return self._extents[inst]

    def _read_extent(self, inst: str) -> _Extent | None:
        node = self._node(inst)
        loops = sum(map(_is_loop, node.attrs.get("generate") or ()))
        unit = self._linker._enclosing_unit_id(inst)
        if unit is None or not (loops or node.attrs.get("array")):
            return None
        vhdl = node.language is Language.VHDL
        env = self._values(unit)
        bounds = self._linker._resolve_loop_bounds(node, loops, env, vhdl)
        array = self._linker._array_ranges_of(inst, env)
        if node.attrs.get("array") and not array:
            return None
        ranges = [bound for bound in (*bounds, *(array or ())) if bound is not None]
        size = 1
        for low, high in ranges:
            size *= high - low + 1
        if len(ranges) != len(bounds) + len(array or ()) or not 0 < size <= MAX_ELEMENTS:
            return None
        status, valid = self._linker._eval_loop_conds(node, bounds, ["*"] * loops, array, env, vhdl)
        if status == "all":
            valid = tuple(product(*(range(low, high + 1) for low, high in ranges)))
        return (tuple(ranges), valid) if valid else None

    @staticmethod
    def _element(child: Node, depth: int, path: Sequence[HierStep], step: HierStep) -> str:
        """Which element of *child* is meant by *step* behind the generate blocks *path*,
        *depth* blocks into its unit."""
        out = []
        for at, scope in enumerate(child.attrs.get("generate") or ()):
            if _is_loop(scope):
                index = _indices(path[at - depth].selects) if at >= depth else []
                out.append(index[0] if len(index) == 1 else "*")
        if child.kind is NodeKind.INSTANCE:
            dims = split_array_dims(child.attrs.get("array")) or []
            own = _indices(step.selects)
            out += own if len(own) == len(dims) else ["*"] * len(dims)
        return _key(i if i.lstrip("-").isdigit() else "*" for i in out)

    def _is_there(self, inst: str, elem: str) -> bool:
        """Whether *inst* has the element *elem*, as far as its elements are known."""
        extent, wanted = self._extent(inst), _indices(elem)
        return extent is None or any(
            all(want in ("*", str(at)) for want, at in zip(wanted, each, strict=False))
            for each in extent[1]
        )

    def _order(self, node: Node, unit: str) -> list[int] | None:
        """The indices of the only dimension of the array *node* of *unit*, from the left."""
        dims = split_array_dims(node.attrs.get("array") or node.attrs.get("unpacked_dims")) or []
        if len(dims) != 1:
            return None
        env, (left, _op, right) = self._values(unit), range_bounds(f"[{dims[0]}]")
        first = eval_const_int(left, env)
        last = eval_const_int(right, env) if right else None
        if first is None or (right and last is None):
            return None
        if last is None:
            first, last = 0, first - 1
        step = 1 if first <= last else -1
        return list(range(first, last + step, step))[: MAX_ELEMENTS + 1]

    def _by_element(
        self, inst: str, parent: str, port: Node, actual: list[HierStep]
    ) -> list[tuple[str, list[HierStep]]]:
        """What the elements of *inst* have on *port* for its connection *actual* in
        *parent*: ``(element, steps)``, the element empty for all of them. It is
        ``i[j]`` in a loop over ``j``, and one of ``i`` for each instance of an array."""
        extent, attrs = self._extent(inst), self._node(inst).attrs
        whole = [("", self._known(parent, actual))]
        if extent is None:
            return whole
        genvars = [str(var) for var in attrs.get("loop_vars") or ()]
        out: list[tuple[str, list[HierStep]]] = []
        if not set(genvars).isdisjoint(_WORD_RE.findall(" ".join(s.selects for s in actual))):
            for each in extent[1]:
                loops = dict(zip(genvars, each, strict=False))
                steps = self._known(parent, actual, loops)
                if not all(i.lstrip("-").isdigit() for s in steps for i in _indices(s.selects)):
                    return whole
                out.append((_key(each), steps))
        elif attrs.get("array") and not actual[-1].selects and not port.attrs.get("unpacked_dims"):
            mine = self._order(self._node(inst), parent)
            for child in self._children(parent, actual[-1].name) if len(actual) == 1 else ():
                theirs = self._order(child, parent)
                if out or mine is None or theirs is None or len(mine) != len(theirs):
                    return whole
                there = dict(zip(mine, theirs, strict=True))
                for each in extent[1]:
                    step = actual[-1]._replace(selects=f"[{there[each[-1]]}]")
                    out.append((_key(each), [step]))
        if not out:
            return whole
        self._varied.add(inst)
        return out

    # -- one unit ------------------------------------------------------------------

    def _look(
        self,
        unit: str,
        steps: Sequence[HierStep],
        labels: list[str],
        blocks: Sequence[int],
        exact: bool = False,
    ) -> _Hits:
        """What *steps* mean in *unit*, from the generate blocks *blocks* of it with
        the *labels*: the innermost of these that knows the first step decides, or,
        with *exact*, only the innermost of all."""
        hits = _Hits()
        #: Depth of the block -> what it holds, with the steps that are left.
        by_depth: dict[int, list[tuple[Node, Sequence[HierStep], str]]] = defaultdict(list)
        for at, step in enumerate(steps):
            for child in self._children(unit, step.name):
                path = _labels(child)
                depth = len(path) - at
                own = list(child.attrs.get("blocks") or ())
                if (
                    depth < 0
                    or (exact and depth != len(labels))
                    or path[:depth] != labels[:depth]
                    or own[:depth] != list(blocks)[:depth]
                    or path[depth:] != [s.name for s in steps[:at]]
                ):
                    continue
                elem = self._element(child, depth, steps[:at], step)
                by_depth[depth].append((child, steps[at:], elem))
        for depth in sorted(by_depth, reverse=True):
            for child, left, elem in by_depth[depth]:
                self._into(child, left, hits, elem)
            if hits.nets or hits.constant:
                hits.blocks = tuple(blocks[:depth])
                break
        return hits

    def _into(self, child: Node, steps: Sequence[HierStep], hits: _Hits, elem: str) -> None:
        """Add to *hits* what *steps*, the first of which is the element *elem* of *child*,
        mean."""
        rest = steps[1:]
        if rest and self._is_bus(child):
            net, constant = self._through_port(child, steps)
            if net is not None:
                hits.nets.append(_Found(net))
            hits.constant = hits.constant or constant
        elif child.kind in _NETS:
            if rest and child.kind is NodeKind.PORT and (bus := self._absent_bus(child)):
                unit = self._linker._enclosing_unit_id(child.id)
                assert unit is not None
                self._absent[bus].add((hier_name(steps), unit))
            hits.nets.append(_Found(child.id, "", bool(rest), elem))
        elif child.kind is NodeKind.INSTANCE and rest:
            if not self._is_there(child.id, elem):
                return
            for target in self._targets.get(child.id, ()):
                if target not in self._linker.node_obj:
                    continue
                self._through.add(self._unit_name(target))
                if self._node(target).attrs.get("unresolved"):
                    continue
                for behind, part in self._behind(target, rest):
                    net = self._net(target, behind, [], ())
                    if net is not None:
                        hits.nets.append(_Found(net, child.id, part, elem))
                    elif self._constant(target, behind):
                        hits.constant = True
        elif rest and child.kind is NodeKind.CLOCKING_BLOCK:
            unit = self._linker._enclosing_unit_id(child.id)
            assert unit is not None
            for behind, part in self._behind(unit, steps):
                net = self._net(unit, behind, [], ())
                if net is not None:
                    hits.nets.append(_Found(net, "", part))
        elif rest:
            hits.stray = True
        else:  # ``.b(bus.m)``, ``.b(g.bus)``: the modport or the instance itself, too
            hits.constant = True

    def _behind(
        self, unit: str, steps: Sequence[HierStep]
    ) -> list[tuple[Sequence[HierStep], bool]]:
        """*steps* in *unit* without the modport of an interface (``m.q``) or a clocking
        block (``cb.q``, #721), and whether only a part of what they name is meant:
        ``.x(q[3:0])`` of a modport gives its nets another name."""
        if len(steps) < 2:
            return [(steps, False)]
        views = [v for v in self._children(unit, steps[0].name) if v.kind in _VIEWS]
        if not views:
            return [(steps, False)]
        for port in (p for view in views for p in view.attrs.get("ports") or ()):
            if port["name"] == steps[1].name and "nets" in port:
                part = bool(port.get("part"))
                return [([*hier_steps(net), *steps[2:]], part) for net in port["nets"]]
        if all(view.kind is NodeKind.MODPORT for view in views):
            return self._behind(unit, steps[1:])  # ``m.cb.q``
        return [(steps[1:], False)]

    # -- interface ports -------------------------------------------------------------

    def _interfaces(self, port: Node) -> list[str]:
        """The interfaces that the type of *port* names."""
        base = str(port.attrs.get("type_text") or "").partition(".")[0].strip()
        self._through.add(base)
        return list(self._linker.definitions.get((NodeKind.INTERFACE, base), ()))

    def _is_bus(self, node: Node) -> bool:
        """Whether *node* is a port of an interface type."""
        if node.kind is not NodeKind.PORT or node.language is Language.VHDL:
            return False
        base = str(node.attrs.get("type_text") or "").partition(".")[0].strip()
        return base == "interface" or bool(self._interfaces(node))

    def _absent_bus(self, port: Node, seen: frozenset[str] = frozenset()) -> str:
        """The interface that the port *port* is of if the build does not have it: an
        instance is connected to it. ``""`` for a port of another type (#721)."""
        base = str(port.attrs.get("type_text") or "").partition(".")[0].strip()
        unit = self._linker._enclosing_unit_id(port.id)
        if not base or port.language is Language.VHDL or unit is None or port.id in seen:
            return ""
        for inst in self._instances.get(unit, ()):
            parent = self._linker._enclosing_unit_id(inst)
            for actual in self._actuals(inst, port) if parent is not None else ():
                assert parent is not None
                for child in self._children(parent, actual[-1].name):
                    if child.kind is NodeKind.INSTANCE or (
                        child.kind is NodeKind.PORT and self._absent_bus(child, seen | {port.id})
                    ):
                        return base
        return ""

    def calls(self, unit: str, calls: Mapping[str, Sequence[str]]) -> None:
        """Note which of the *calls* (``x.u.f()``) and events (``x.u.cb``) through a path in
        *unit* are not followed (#721)."""
        for name, owners in calls.items():
            absent = [
                owner
                for owner in owners
                if not any(self._linker.definitions.get((kind, owner)) for kind in _UNITS)
            ]
            for owner in absent:
                self._absent[owner].add((name, unit))
            if owners:
                continue
            if self._subroutines is None:
                self._subroutines = {
                    node.name
                    for node in self._linker.node_obj.values()
                    if node.kind in CALLED_KINDS and node.attrs.get("of_unit")
                }
            first, *_, last = hier_steps(name.removesuffix("()"))
            if last.name in self._subroutines and (
                any(self._linker.definitions.get((kind, first.name)) for kind in _UNITS)
                or any(
                    c.kind in (NodeKind.INSTANCE, NodeKind.PORT)
                    for c in self._children(unit, first.name)
                )
            ):
                self._lost_calls[unit].add(name)

    def _through_port(self, port: Node, path: Sequence[HierStep]) -> tuple[str | None, bool]:
        """The net *path*, ``b.q``, of the unit of the interface port *port*: ``bus.q`` for
        each instance of the unit that connects ``bus``. And whether that is no net."""
        unit = self._linker._enclosing_unit_id(port.id)
        assert unit is not None
        name, rest = hier_name(path), path[1:]
        held = self._up.get((unit, name))
        if held is not None:
            self._through |= held[2]
            return held[0], held[1]
        outer, self._through = self._through, {self._unit_name(unit)}
        self._up[unit, name] = (None, False, self._through)
        view = str(port.attrs.get("type_text") or "").partition(".")[2].strip()
        own: str | None = None
        constant = joined = False
        for inst in sorted(set(self._instances.get(unit, ()))):
            parent = self._linker._enclosing_unit_id(inst)
            actuals = self._actuals(inst, port) if parent is not None else []
            joined = joined or bool(actuals)
            for elem, actual in (
                pair
                for each in actuals
                for pair in self._by_element(inst, parent or "", port, each)
            ):
                viewed = len(actual) > 1 and actual[-1].name == view
                at = -2 if viewed else -1  # ``b[1]`` for ``bus`` is ``bus[1]``
                steps = list(actual)
                steps[at] = steps[at]._replace(selects=steps[at].selects + path[0].selects)
                # The modport is said by the type, the connection or the name; once is enough.
                named = len(rest) > 1 and rest[0].name == view
                if view and not viewed and not named:
                    steps.append(HierStep(view))
                steps += rest[1:] if viewed and named else rest
                node = self._node(inst)
                assert parent is not None
                hits = self._look(parent, steps, _labels(node), node.attrs.get("blocks") or ())
                constant = constant or ((hits.constant or hits.stray) and not hits.nets)
                if hits.nets:
                    own = own or self._make(unit, name, ())
                    net = self._stand_for(parent, steps, hits)
                    self._tie(own, _Found(net, inst, elem=elem), down=False, several=False)
        if own is None and not constant:
            own, constant = self._unconnected(unit, name, port, rest, joined)
        if own is not None:
            self._ported.add(own)
        self._up[unit, name] = (own, constant, self._through)
        self._through = self._through | outer
        return own, constant

    def _unconnected(
        self, unit: str, name: str, port: Node, rest: Sequence[HierStep], joined: bool
    ) -> tuple[str | None, bool]:
        """:meth:`_through_port` where nothing the build holds is on *port*: a net of its
        own, if the interface has one of that name."""
        view = str(port.attrs.get("type_text") or "").partition(".")[2].strip()
        units = self._interfaces(port)
        steps = [HierStep(view), *rest] if view and rest[0].name != view else list(rest)
        for target in units:
            for behind, part in self._behind(target, steps):
                net = self._net(target, behind, [], ())
                if net is None:
                    if self._constant(target, behind):
                        return None, True
                    continue
                if joined:
                    return None, False  # connected to something that is not known
                own = self._make(unit, hier_name([HierStep(port.name), *behind]), ())
                held = self._node(net).attrs
                self._graph.nodes[own]["attrs"].update(
                    {k: held[k] for k in ("type_text", "unpacked_dims") if k in held}
                )
                if (named := self._make(unit, name, ())) != own:  # ``b.m.q``, ``b.cb.q``
                    self._tie(named, _Found(own, "", part), down=False, several=False)
                return named, False
        if units or joined:
            return None, False
        own = self._make(unit, name, ())  # ``interface b`` of a top level
        self._graph.nodes[own]["attrs"]["undeclared"] = True
        return own, False

    def _actuals(self, inst: str, port: Node) -> list[list[HierStep]]:
        """What the instance *inst* connects to *port*. ``.*`` counts only for a port
        that has no connection of its own."""
        out: list[list[HierStep]] = []
        implied: list[list[HierStep]] = []
        for _inst, to, data in self._graph.out_edges(inst, data=True):
            if data["kind"] is EdgeKind.CONNECTS and to == port.id:
                text = str(data["attrs"].get("expr_text") or "").strip()
                if text == ".*":
                    implied = [[HierStep(port.name)]]
                elif (steps := hier_steps(without_comments(text))) and steps not in out:
                    out.append(steps)
        return out or implied

    def _constant(self, unit: str, steps: Sequence[HierStep]) -> bool:
        hits = self._look(unit, steps, [], ())
        return (hits.constant or hits.stray) and not hits.nets

    def _net(
        self, unit: str, steps: Sequence[HierStep], labels: list[str], blocks: Sequence[int]
    ) -> str | None:
        """The net of *unit* that stands for *steps*, looked up in it and below: the
        declared one for a plain name."""
        hits = self._look(unit, steps, labels, blocks)
        if not hits.nets:
            return None
        if len(steps) == 1 and len(hits.nets) == 1 and not hits.blocks:
            return hits.nets[0].net
        return self._stand_for(unit, steps, hits)

    def _stand_for(
        self, unit: str, steps: Sequence[HierStep], hits: _Hits, name: str | None = None
    ) -> str:
        """The net of *unit*, called *name*, for *hits*, what *steps* mean in it."""
        name = name or hier_name(steps)
        key = (unit, name, hits.blocks)
        held = self._nets.get(key)
        if held is None:
            held = self._nets[key] = self._make(unit, name, hits.blocks)
        for found in hits.nets:
            if found.net != held:  # that of an interface port is made there
                self._tie(held, found, down=True, several=len(hits.nets) > 1)
        return held

    # -- upwards -------------------------------------------------------------------

    def _above(
        self,
        unit: str,
        steps: Sequence[HierStep],
        seen: frozenset[str] = frozenset(),
        name: str | None = None,
    ) -> tuple[str | None, bool]:
        """The net of *unit*, called *name*, that stands for *steps* in the units around
        it, and whether these mean something that is no net."""
        name = name or hier_name(steps)
        held = self._up.get((unit, name))
        if held is not None:
            self._through |= held[2]
            return held[0], held[1]
        if len(seen) > MAX_UP:
            return None, False
        outer, self._through = self._through, {self._unit_name(unit)}
        self._up[unit, name] = (None, False, self._through)  # in a unit that holds itself
        own: str | None = None
        constant = stray = False
        for inst in sorted(set(self._instances.get(self._entity(unit), ()))):
            parent = self._linker._enclosing_unit_id(inst)
            if parent is None or parent in seen:
                continue
            node = self._node(inst)
            hits = self._look(parent, steps, _labels(node), node.attrs.get("blocks") or ())
            rest = steps
            if not hits.nets and not hits.constant and self._unit_name(parent) == steps[0].name:
                rest, stray = steps[1:], stray or hits.stray
                hits = self._look(parent, rest, [], ()) if rest else hits
            stray = stray or hits.stray
            constant = constant or (hits.constant and not hits.nets)
            if hits.nets:
                plain = len(rest) == 1 and len(hits.nets) == 1
                net: str | None = hits.nets[0].net if plain else self._stand_for(parent, rest, hits)
            elif hits.constant:
                continue
            else:
                net, other = self._above(parent, steps, seen | {unit})
                constant = constant or other
            if net is not None:
                own = own or self._make(unit, name, ())
                self._tie(own, _Found(net, inst), down=False, several=False)
        constant = constant or (stray and own is None)
        self._up[unit, name] = (own, constant, self._through)
        self._through = self._through | outer
        return own, constant

    def _at_top(self, unit: str, steps: Sequence[HierStep], name: str | None = None) -> str | None:
        """The net in *unit*, called *name* there, that stands for one of another top
        level (``glbl.GSR``)."""
        self._through.add(steps[0].name)
        for kind in _UNITS:
            for top in self._linker.definitions.get((kind, steps[0].name), ()):
                if len(steps) < 2 or self._instances.get(top) or top == unit:
                    continue
                net = self._net(top, steps[1:], [], ())
                if net is not None:
                    own = self._make(unit, name or hier_name(steps), ())
                    self._tie(own, _Found(net, "", False), down=False, several=False)
                    self._graph.nodes[own]["attrs"]["far"] = True
                    return own
        return None

    # -- external names of VHDL --------------------------------------------------------

    def external(
        self, unit: str, name: str, path: ExternalPath, src: str
    ) -> tuple[list[str], float]:
        """:meth:`resolve` for the external name *name* with *path*."""
        self._through = {self._unit_name(unit)}
        path = path._replace(steps=tuple(self._known(unit, path.steps)))
        node = self._node(src)
        labels, blocks = _labels(node), tuple(node.attrs.get("blocks") or ())
        if path.root or path.unit:
            labels, blocks = [], ()  # means the same everywhere in the unit
        net, constant = self._external(unit, name, path, labels, blocks)
        if net is None and path.root and not constant:
            net = self._at_top(unit, path.steps, name)
        return self._result(unit, name, net, constant)

    def _external(
        self,
        unit: str,
        name: str,
        path: ExternalPath,
        labels: list[str],
        blocks: tuple[int, ...],
        seen: frozenset[str] = frozenset(),
    ) -> tuple[str | None, bool]:
        """The net *name* of *unit* that stands for *path* from the generate statements
        and blocks *blocks* with the *labels*, and whether it means no net."""
        key = (unit, f"{name}#{'.'.join(map(str, blocks))}")
        held = self._up.get(key)
        if held is not None:
            self._through |= held[2]
            return held[0], held[1]
        if len(seen) > MAX_UP:
            return None, False
        outer, self._through = self._through, {self._unit_name(unit)}
        self._up[key] = (None, False, self._through)  # in a unit that holds itself
        own: str | None = None
        hits = _Hits()
        here = len(blocks) - path.up
        if path.root and self._unit_name(unit) == path.steps[0].name:
            hits = self._look(unit, path.steps[1:], [], ())
        elif not path.root and here >= 0:
            hits = self._look(unit, path.steps, labels[:here], blocks[:here], exact=True)
        constant = hits.constant and not hits.nets
        for found in hits.nets:
            own = own or self._make(unit, name, blocks)
            self._tie(own, found, down=True, several=len(hits.nets) > 1)
        if not hits.nets and not constant and (path.root or here < 0):
            for inst in sorted(set(self._instances.get(self._entity(unit), ()))):
                parent = self._linker._enclosing_unit_id(inst)
                if parent is None or parent in seen:
                    continue
                node = self._node(inst)
                # The region that holds the instance is one up from the unit's own.
                above = path if path.root else path._replace(up=-here - 1, unit=False)
                around = () if path.root else tuple(node.attrs.get("blocks") or ())
                net, other = self._external(
                    parent, external_name(above), above, _labels(node), around, seen | {unit}
                )
                constant = constant or other
                if net is not None:
                    own = own or self._make(unit, name, blocks)
                    self._tie(own, _Found(net, inst), down=False, several=False)
        self._up[key] = (own, constant and own is None, self._through)
        self._through = self._through | outer
        return own, constant and own is None

    # -- the nets --------------------------------------------------------------------

    def _make(self, unit: str, name: str, blocks: tuple[int, ...]) -> str:
        """A net *name* of *unit*; the like-named ones of two generate blocks differ."""
        where = ".".join(map(str, blocks))
        net = package_net_id(unit, name + (f"#{where}" if where else ""))
        if net not in self._graph:
            holder = self._node(unit)
            self._linker.add_named_net(
                unit,
                net,
                name,
                {"hier": True, "refers_to": f"{holder.qualified_name or holder.name}.{name}"},
            )
            self._made.append(net)
            self._confidence[net] = CONFIDENCE_RESOLVED
        return net

    def _tie(self, net: str, found: _Found, *, down: bool, several: bool) -> None:
        attrs: dict[str, Any] = {}
        if found.inst:
            attrs = {"inst": found.inst, "down": True} if down else {"inst": found.inst}
        held, own = self._node(found.net).attrs, self._graph.nodes[net]["attrs"]
        first = not any(
            d["kind"] is EdgeKind.REFERS_TO for _u, _v, d in self._graph.out_edges(net, data=True)
        )
        shape = {k: held[k] for k in ("type_text", "unpacked_dims", "undeclared") if k in held}
        if found.member:
            shape = {"undeclared": True}  # of a width that is not known
        if found.elem:
            attrs["elem"] = found.elem
        if first:
            own.update(shape)
        elif shape != {k: own[k] for k in ("type_text", "unpacked_dims", "undeclared") if k in own}:
            own["undeclared"] = True
        confidence = CONFIDENCE_AMBIGUOUS if several else CONFIDENCE_RESOLVED
        confidence = min(confidence, self._confidence.get(found.net, CONFIDENCE_RESOLVED))
        self._confidence[net] = min(self._confidence.get(net, confidence), confidence)
        self._linker._emit_edge(net, found.net, EdgeKind.REFERS_TO, confidence, attrs)

    def resolve(self, unit: str, name: str, src: str) -> tuple[list[str], float]:
        """(ids, confidence) of the net that *name* means in *unit* for the reference
        of *src*. ([], 0) for what is no net."""
        self._through = {self._unit_name(unit)}
        steps = self._known(unit, hier_steps(name))
        node = self._node(src)
        hits = self._look(unit, steps, _labels(node), node.attrs.get("blocks") or ())
        net: str | None = None
        constant, stray = hits.constant, hits.stray
        if hits.nets:
            net = self._stand_for(unit, steps, hits, name)
        elif not constant and len(steps) > 1 and steps[0].name == self._unit_name(unit):
            # ``top.q`` in ``top``, in a block that has a ``q`` of its own.
            hits = self._look(unit, steps[1:], [], ())
            net = self._stand_for(unit, steps[1:], hits, name) if hits.nets else None
            constant, stray = hits.constant, stray or hits.stray
        if net is None and not constant:
            net, constant = self._above(unit, steps, name=name)
            if net is None and not constant:
                net = self._at_top(unit, steps, name)
        return self._result(unit, name, net, constant or stray)

    def _result(
        self, unit: str, name: str, net: str | None, constant: bool
    ) -> tuple[list[str], float]:
        """What :meth:`resolve` returns for the *net* that *name* is; a stub for one that
        is not in the design."""
        if net is None and constant:
            return [], 0.0
        if net is None:
            net = self._linker._stub_child(unit, NodeKind.SIGNAL, name)
            self._confidence[net] = CONFIDENCE_AMBIGUOUS
            self._lost[unit].add(name)
        attrs = self._graph.nodes[net]["attrs"]
        attrs["through"] = sorted({*attrs.get("through", ()), *self._through})
        return [net], self._confidence[net]

    def starts(self, unit: str, name: str, src: str) -> bool:
        """Whether *unit* itself knows the first step of *name* for *src*: an instance,
        a generate block."""
        node = self._node(src)
        hits = self._look(unit, hier_steps(name), _labels(node), node.attrs.get("blocks") or ())
        return bool(hits.nets or hits.constant)

    def member(
        self, unit: str, name: str, ids: list[str], confidence: float
    ) -> tuple[list[str], float]:
        """(ids, *confidence*) of the net *name* of *unit*, a member of the variable
        *ids* of a package (``s.a``, #573)."""
        net = self._make(unit, name, ())
        for target in ids:
            self._tie(net, _Found(target, "", True), down=False, several=len(ids) > 1)
        return [net], confidence

    # -- when all are resolved -----------------------------------------------------

    def finish(self) -> list[str]:
        """Mark what the analysis has to know of each net, and say which names were
        not found."""
        self._split()
        for net in self._made:
            self._mark(net)
        out = []
        for what, lost in (
            (_NO_NET, self._lost),
            (_FAR_CALL, self._lost_calls),
        ):
            for unit, names in sorted(lost.items()):
                node = self._node(unit)
                listed = ", ".join(f"`{_said(name)}`" for name in sorted(names)[:MAX_LISTED])
                more = len(names) - MAX_LISTED
                out.append(
                    f"{node.file}: {listed}{f' and {more} more' if more > 0 else ''} in "
                    f"`{node.name}`: {what}; a crossing through "
                    f"{'it' if len(names) == 1 else 'them'} is not listed"
                )
        for owner, uses in sorted(self._absent.items()):
            name, unit = min(uses)
            out.append(
                f"`{owner}` (of `{name}` in `{self._node(unit).name}`) is not in the build: a "
                "crossing through it is not listed"
            )
        return out

    def _split(self) -> None:
        """Keep the element (``elem``) of a name only where that makes a difference: of an
        instance whose elements may differ, and of a net in a loop that everything names
        by a constant index. Such nets are ``apart`` from the declared one."""
        graph = self._graph
        named: dict[str, list[tuple[str, int, dict[str, Any]]]] = defaultdict(list)
        for net in self._made:
            for _u, target, key, data in list(graph.out_edges(net, keys=True, data=True)):
                if data["kind"] is EdgeKind.REFERS_TO and "elem" in data["attrs"]:
                    named[data["attrs"].get("inst") or target].append((net, key, data["attrs"]))
        for at, ties in named.items():
            if self._node(at).kind is not NodeKind.INSTANCE:
                self._part(at, [(net, attrs) for net, _key, attrs in ties])
                continue
            extent = self._extent(at)
            if (
                extent is not None
                and len(extent[1]) > 1
                and self._differ(at, [net for net, _key, _attrs in ties])
            ):
                held = {
                    "ranges": [list(r) for r in extent[0]],
                    "valid": [list(v) for v in extent[1]],
                }
                for net, _key, _attrs in ties:
                    graph.nodes[net]["attrs"].setdefault("inst_elements", {})[at] = held
                continue
            seen: set[tuple[str, str]] = set()
            for net, key, attrs in ties:
                del attrs["elem"]
                target = next(v for _u, v, k in graph.out_edges(net, keys=True) if k == key)
                if (net, target) in seen:
                    graph.remove_edge(net, target, key)
                seen.add((net, target))

    def _differ(self, inst: str, nets: Iterable[str]) -> bool:
        """Whether the elements of *inst*, which *nets* name, may be on different clocks or
        driven by different things: its connections say so, or a name does."""
        node = self._node(inst)
        genvars = {str(var) for var in node.attrs.get("loop_vars") or ()}
        return bool(
            inst in self._varied
            or node.attrs.get("array")
            or any(self._node(t).kind is NodeKind.INTERFACE for t in self._targets.get(inst, ()))
            or any(
                data["kind"] is EdgeKind.CONNECTS
                and not genvars.isdisjoint(_WORD_RE.findall(str(data["attrs"].get("expr_text"))))
                for _u, _v, data in self._graph.out_edges(inst, data=True)
            )
            or any(
                data["kind"] in (EdgeKind.DRIVES, EdgeKind.REFERS_TO)
                for net in nets
                for _u, _v, data in self._graph.in_edges(net, data=True)
            )
        )

    def _part(self, net: str, ties: Sequence[tuple[str, dict[str, Any]]]) -> None:
        """Make a net of its own of each element of *net*, which a generate loop declares,
        if all that is said of it is *ties*, names with constant indices."""
        others = [
            data
            for _u, _v, data in (
                *self._graph.in_edges(net, data=True),
                *self._graph.out_edges(net, data=True),
            )
            if data["kind"] is not EdgeKind.DECLARES
        ]
        if len(others) != len(ties) or any("*" in attrs["elem"] for _net, attrs in ties):
            for _net, attrs in ties:
                del attrs["elem"]
            return
        first: dict[str, str] = {}
        for name, attrs in sorted(ties, key=lambda tie: (tie[1]["elem"], tie[0])):
            attrs["apart"] = True
            one = first.setdefault(attrs["elem"], name)
            if one != name:
                self._linker._emit_edge(name, one, EdgeKind.REFERS_TO, self._confidence[name], {})

    def _mark(self, net: str) -> None:
        """``buses`` on a net that leads into interfaces with several instances, which the
        analysis has to tell apart (#572), and ``peek`` on a net that looks into another
        module or out of its own: what it clocks is no evidence about the net. One that
        leads only into interfaces is as good as a port. ``outside`` names its unit, if
        nothing instantiates that: it may be a testbench."""
        attrs = self._graph.nodes[net]["attrs"]
        for inst in {
            data["attrs"].get("inst")
            for _u, _v, data in self._graph.out_edges(net, data=True)
            if data["kind"] is EdgeKind.REFERS_TO and data["attrs"].get("down")
        } - {None}:
            shared = [
                t
                for t in self._targets.get(inst, ())
                if self._node(t).kind is NodeKind.INTERFACE and len(self._instances[t]) > 1
            ]
            if shared:
                attrs["buses"] = sorted({*attrs.get("buses", ()), *shared})
        if net in self._ported:
            return
        ties = [
            data["attrs"]
            for _u, _v, data in self._graph.out_edges(net, data=True)
            if data["kind"] is EdgeKind.REFERS_TO
        ]
        far = attrs.pop("far", False)
        insts = [str(tie["inst"]) for tie in ties if tie.get("inst")]
        if not insts and not far:
            return  # a net of the unit itself
        units = [t for inst in insts for t in self._targets.get(inst, ())]
        if (
            not far
            and all(tie.get("down") for tie in ties)
            and all(self._node(unit).kind is NodeKind.INTERFACE for unit in units)
        ):
            return
        attrs["peek"] = True
        unit = next(
            u
            for u, _v, data in self._graph.in_edges(net, data=True)
            if data["kind"] is EdgeKind.DECLARES
        )
        if not self._instances.get(self._entity(unit)):
            attrs["outside"] = self._unit_name(unit)


def link_names(linker: _Linker, waiting: Iterable[Callable[[HierNames], None]]) -> None:
    """Resolve the references of *waiting*, that name nets by their path."""
    waiting = list(waiting)
    if not waiting:
        return
    names = HierNames(linker)
    for resolve in waiting:
        resolve(names)
    linker.warnings.extend(names.finish())
