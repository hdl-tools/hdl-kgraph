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

The names are looked up when all else is linked, as they follow the instances. An
element is not told from the others: ``g[1].p.q`` is ``p.q`` of every ``g``.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NamedTuple

from hdl_kgraph.graph.selects import without_comments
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
        by_depth: dict[int, list[tuple[Node, Sequence[HierStep]]]] = defaultdict(list)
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
                by_depth[depth].append((child, steps[at:]))
        for depth in sorted(by_depth, reverse=True):
            for child, left in by_depth[depth]:
                self._into(child, left, hits)
            if hits.nets or hits.constant:
                hits.blocks = tuple(blocks[:depth])
                break
        return hits

    def _into(self, child: Node, steps: Sequence[HierStep], hits: _Hits) -> None:
        """Add to *hits* what *steps*, the first of which is *child*, mean."""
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
            hits.nets.append(_Found(child.id, "", bool(rest)))
        elif child.kind is NodeKind.INSTANCE and rest:
            for target in self._targets.get(child.id, ()):
                if target not in self._linker.node_obj:
                    continue
                self._through.add(self._unit_name(target))
                if self._node(target).attrs.get("unresolved"):
                    continue
                for behind, part in self._behind(target, rest):
                    net = self._net(target, behind, [], ())
                    if net is not None:
                        hits.nets.append(_Found(net, child.id, part))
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
            for actual in self._actuals(inst, port) if parent is not None else ():
                joined = True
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
                    self._tie(own, _Found(net, inst), down=False, several=False)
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

    def _stand_for(self, unit: str, steps: Sequence[HierStep], hits: _Hits) -> str:
        name = hier_name(steps)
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
        self, unit: str, steps: Sequence[HierStep], seen: frozenset[str] = frozenset()
    ) -> tuple[str | None, bool]:
        """The net of *unit* that stands for *steps* in the units around it, and
        whether these mean something that is no net."""
        name = hier_name(steps)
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
        steps = hier_steps(name)
        node = self._node(src)
        hits = self._look(unit, steps, _labels(node), node.attrs.get("blocks") or ())
        net: str | None = None
        constant, stray = hits.constant, hits.stray
        if hits.nets:
            net = self._stand_for(unit, steps, hits)
        elif not constant and len(steps) > 1 and steps[0].name == self._unit_name(unit):
            # ``top.q`` in ``top``, in a block that has a ``q`` of its own.
            hits = self._look(unit, steps[1:], [], ())
            net = self._stand_for(unit, steps, hits) if hits.nets else None
            constant, stray = hits.constant, stray or hits.stray
        if net is None and not constant:
            net, constant = self._above(unit, steps)
            if net is None and not constant:
                net = self._at_top(unit, steps)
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
