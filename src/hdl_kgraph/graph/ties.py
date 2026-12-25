"""The nets a ``set_case_analysis`` holds for, instance by instance (#657).

Aliasing is name-level: a module has one node per port, so a net tied at one
instance (``bf u1(.i(a))``) is one net with what the other instances connect
there (``bf u2(.i(b))``), and the tie hid the crossings of ``b``, too.
:func:`tie_scope` finds the ports that are tied in one instance and not in
another; their modules are analysed per instance, like one on two clocks
(:func:`~hdl_kgraph.graph.clocks.instance_contexts`). Where that is not possible
(:data:`~hdl_kgraph.graph.clocks.MAX_CONTEXTS`) the tie does not hold: a
crossing too many is listed, not one too few.

An input pin (``get_pins v/en``) is tied behind the pin only. The net in front of
it goes to other instances, too, and stays one net with the pin; the tie is one
of the reads behind the pin (:attr:`TiedNets.reads`).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Container, Iterable, Mapping
from dataclasses import dataclass, field

from hdl_kgraph.graph import clocks

#: How a constraint names a tied net: ``(constraint id, query, pattern, instance
#: chain)``.
Naming = tuple[str, str, str, tuple[str, ...]]

#: Stands for the module of an object with too many instance chains to compare.
_UNKNOWN = ""


@dataclass
class TieScope:
    """What tells the instances on a tied net from the others: the *modules* to
    analyse per instance, the ports tied in some instances only (*mixed*), and
    the port connections on the way (*bindings*, with those of a part of a net,
    of an expression and of nothing). *needs* are the modules without which the
    net of an instance path stands for other instances, too; *inputs* are the
    input ports named by the constraints."""

    modules: tuple[str, ...] = ()
    mixed: frozenset[str] = frozenset()
    bindings: list[clocks.Binding] = field(default_factory=list)
    needs: dict[str, frozenset[str]] = field(default_factory=dict)
    inputs: frozenset[str] = frozenset()

    def pin(self, net: str, namings: Iterable[Naming]) -> bool:
        """Whether *net* is an input port that the constraints name as a pin."""
        return clocks.base_id(net) in self.inputs and all(
            query == "pins" for _tc, query, _pattern, _via in namings
        )


@dataclass(frozen=True)
class TiedNets:
    """The ties in the ids of one view: alias-root -> value, and for a tied input
    pin each net behind it, as read there -> value (``""`` if unknown). *nets* are
    the tied nets for which one of the two holds."""

    roots: dict[str, str]
    reads: dict[str, str]
    nets: frozenset[str] = frozenset()


class Ties(dict[str, str]):
    """The tied nets, each with its value (:func:`~hdl_kgraph.graph.clocks.
    case_analysis_ties`), the input *pins* among them and their *scope*."""

    def __init__(self, values: Mapping[str, str], pins: Iterable[str], scope: TieScope) -> None:
        super().__init__(sorted(values.items()))
        self.pins = frozenset(pins)
        self.scope = scope

    def held(self, view: clocks.AliasView) -> TiedNets:
        """The ties that hold in *view*."""
        ctx, scope = view.contexts, self.scope
        bindings = scope.bindings if ctx is None else ctx.bindings(scope.bindings)
        split = set() if ctx is None else ctx.paths.keys() - ctx.real
        merged = clocks.still_merged(scope.mixed, bindings, view.uf) | view.choices
        unsure = {view.find(formal) for formal in merged}
        roots: dict[str, str] = {}
        reads: dict[str, str] = {}
        nets: set[str] = set()
        for net, value in self.items():
            if clocks.ctx_path(net) is None and scope.needs.get(net, frozenset()) - split:
                continue  # also the net of an instance that the path does not name
            if net in self.pins:
                nets.add(net)
                for copy in view.standing(net):
                    _join(reads, copy, value)
                continue
            for root in view.roots_of(net):
                if root not in unsure:
                    nets.add(net)
                    _join(roots, root, value)
        return TiedNets(roots, _behind(reads, bindings) if reads else reads, frozenset(nets))


def not_held(
    named: Mapping[str, Iterable[Naming]], nets: Container[str], matched: set[tuple[str, str]]
) -> set[tuple[str, str]]:
    """The ``(constraint id, pattern)`` of the objects that tie none of the nets they
    name (*named*: net -> how) as none is in *nets* (:attr:`TiedNets.nets`), no
    longer in *matched*."""
    objects: dict[bool, set[tuple[str, str]]] = {True: set(), False: set()}
    for net, namings in named.items():
        objects[net in nets].update((tc, pattern) for tc, _query, pattern, _via in namings)
    out = objects[False] - objects[True]
    matched -= out
    return out


def _join(values: dict[str, str], net: str, value: str) -> None:
    if values.setdefault(net, value) != value:
        values[net] = ""


def held(view: clocks.AliasView, ties: Iterable[str] | Mapping[str, str]) -> TiedNets:
    """:meth:`Ties.held`, for *ties* that may be plain net ids or a mapping of them
    to their values."""
    if isinstance(ties, Ties):
        return ties.held(view)
    values = dict(ties) if isinstance(ties, Mapping) else dict.fromkeys(ties, "")
    return Ties(values, (), TieScope()).held(view)


def modules_of(ties: Iterable[str] | Mapping[str, str] | None) -> tuple[str, ...]:
    """The modules another view has to analyse per instance for *ties*."""
    return ties.scope.modules if isinstance(ties, Ties) else ()


def _behind(pins: Mapping[str, str], bindings: Iterable[clocks.Binding]) -> dict[str, str]:
    """*pins* and the ports below them that are connected to nothing else."""
    out = dict(pins)
    actuals, formals = _connections(bindings)
    todo = sorted(out)
    while todo:
        for formal in sorted(formals.get(todo.pop(), ())):
            if formal not in out and actuals[formal] <= out.keys():
                values = {out[net] for net in actuals[formal]}
                out[formal] = values.pop() if len(values) == 1 else ""
                todo.append(formal)
    return out


def _connections(
    bindings: Iterable[clocks.Binding],
) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """Port -> the nets connected to it, and net -> the ports it goes to."""
    actuals: dict[str, set[str]] = defaultdict(set)
    formals: dict[str, set[str]] = defaultdict(set)
    for _inst, formal, actual, _conf in bindings:
        actuals[formal].add(actual)
        formals[actual].add(formal)
    return actuals, formals


def _spread(start: Iterable[str], after: Mapping[str, Iterable[str]]) -> set[str]:
    found = set(start)
    todo = list(found)
    while todo:
        fresh = set(after.get(todo.pop(), ())) - found
        found |= fresh
        todo.extend(fresh)
    return found


def tie_scope(
    named: Mapping[str, Iterable[Naming]],
    bindings: list[clocks.Binding],
    linked: Iterable[clocks.SelectBinding],
    hierarchy: Callable[[], clocks.Hierarchy],
    name_of: Callable[[str], str],
    directions: Callable[[], Mapping[str, str]],
) -> TieScope:
    """The :class:`TieScope` of the *named* nets (net -> how the constraints name
    it). *bindings* are the ports connected to a net, *linked* those connected to
    a part of one or an expression. Shared by both builders."""
    if not named:
        return TieScope()
    ways = directions()
    scope = TieScope(
        inputs=frozenset(n for n in named if ways.get(n, "").lower() in clocks.INPUT_DIRECTIONS)
    )
    chains = clocks._SdcChains(hierarchy, name_of)
    for net, namings in sorted(named.items()):
        needs = [_needs(chains, net, naming) for naming in sorted(namings)]
        if all(needs):  # no object names the net in every instance
            scope.needs[net] = frozenset().union(*needs)
    every = clocks.with_links(bindings, linked)
    actuals, formals = _connections(every)
    pins = {net for net, namings in named.items() if scope.pin(net, namings)}
    nets = named.keys() - pins
    near = _spread(nets, actuals) | pins  # the nets above, in any instance
    ports = _spread(near, formals)
    opened = clocks.unbound_formals(every, hierarchy)(sorted(ports - near))
    for _inst, formal, actual, _conf in opened:
        actuals[formal].add(actual)
    # The nets that are tied in every instance of their unit: also those above one
    # that is named in every instance, else only the net it always is one with.
    whole = _spread(nets - scope.needs.keys(), actuals)
    always = whole | named.keys()
    todo = sorted(always)
    while todo:
        net = todo.pop()
        fresh = {port for port in formals.get(net, ()) if actuals[port] <= always}
        if net not in pins and len(above := actuals.get(net, set())) == 1:
            fresh |= above
        todo.extend(sorted(fresh - always))
        always |= fresh
    scope.mixed = frozenset(p for p in ports - always if len(actuals.get(p, ())) > 1)
    scope.bindings = [b for b in (*every, *opened) if b[1] in ports]
    declarers = hierarchy().declarers(sorted(set(map(clocks.whole_net, scope.mixed))))
    scope.modules = tuple(
        sorted(
            {
                *(module for found in declarers.values() for module in found),
                *(module for found in scope.needs.values() for module in found),
            }
            - {_UNKNOWN}
        )
    )
    return scope


def _needs(chains: clocks._SdcChains, net: str, naming: Naming) -> set[str]:
    """The modules to analyse per instance for the copies of *net* to tell the
    instances of *naming* from the others; none if it names them all."""
    _tc, query, pattern, via = naming
    path = list(via) or clocks.object_path(query, pattern)
    if not path:
        return set()
    found = chains.expansion_roots(net, path, by_id=bool(via))
    return found or ({_UNKNOWN} if chains.too_many(net, path) else set())


def apart(modules: Iterable[str], view: clocks.AliasView) -> list[str]:
    """Those of *modules* that *view* does not analyse per instance."""
    ctx = view.contexts
    split: Container[str] = () if ctx is None else ctx.paths.keys() - ctx.real
    return [module for module in modules if module not in split]
