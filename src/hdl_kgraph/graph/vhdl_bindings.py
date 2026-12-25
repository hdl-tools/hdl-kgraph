"""Which binding of a VHDL design binds a component instance (#418, #686).

A component is bound to an entity by a *configuration declaration*, by a
*configuration specification* among the declarations of an architecture, a block or
a generate statement, or, without either, to the entity of its name (IEEE 1076
§3.4, §7.3). Pass 1 records the first two as BINDS refs, pass 2 makes a
:class:`Binding` of each and asks :func:`governing` for those of an instance.

* Both bind the instances of the innermost block only: that of an architecture says
  nothing about an instance in a generate statement of it. Where such an instance
  has no other binding and there is no entity of the component's name, the design
  leaves it unbound; it is read as bound by the nearest block around it that binds
  the component, rather than not at all.
* A configuration declaration comes before a specification, and both before the
  default. In each, a label comes before ``all`` before ``others``.
* ``for g(0)`` and ``for g(1 to 3)`` may bind the iterations of a loop to different
  entities. The graph has one node for them, which then has several bindings, as it
  has where two configurations of an entity differ. Iterations that no configuration
  binds have their specification or default besides; so they have where the bounds
  are not known to leave none.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from itertools import product
from typing import Any

from hdl_kgraph.names import vhdl_name
from hdl_kgraph.schema import Node

#: Loops of more iterations in all are not counted one by one.
MAX_ITERATIONS = 4096

_RANGE_RE = re.compile(r"(.+?)\s+(to|downto)\s+(.+)", re.IGNORECASE | re.DOTALL)
_RANKS = {"all": 1, "others": 2}


@dataclass(frozen=True)
class Target:
    """What a binding binds an instance to."""

    #: The entity; the configuration, or the component that is left open, if there
    #: is no entity (``missing``).
    name: str
    library: str | None = None
    architecture: str | None = None
    #: ``"configuration"`` for one that is not parsed, ``"open"`` for ``use open``.
    missing: str | None = None
    #: The CONFIGURATION node that ``use configuration`` names.
    via: str | None = None


@dataclass(frozen=True, eq=False)
class Binding:
    """One component configuration or configuration specification."""

    #: The CONFIGURATION, or the ARCHITECTURE with the specification.
    by: str
    #: The labels it binds, ``"all"`` or ``"others"``.
    instances: list[str] | str
    #: The architecture, and in it the blocks: of a configuration the label and the
    #: index of each, of a specification the numbers (the ``blocks`` attr).
    block: str | None
    scopes: tuple[tuple[str, str | None], ...]
    blocks: tuple[int, ...] | None
    targets: tuple[Target, ...]
    #: ``[formal, names of the component's ports]`` of its port map, if any.
    port_map: list[list[Any]] | None = None
    #: ``[formal, expression]`` of its generic map (#697), and of that of a
    #: configuration which adds to the binding.
    generic_map: list[list[Any]] | None = None
    rebound: tuple[tuple[Any, Any], ...] = ()

    @property
    def is_specification(self) -> bool:
        return self.blocks is not None

    def rank(self, inst: Node) -> int | None:
        """How closely it names *inst*, 0 the closest; ``None`` if not at all."""
        if isinstance(self.instances, str):
            return _RANKS[self.instances]
        return 0 if inst.name in self.instances else None


#: One dimension of what a block configuration covers: every iteration, those from
#: one number to another, or some that are not known.
_EVERY, _SOME = "every", "some"
_Part = str | tuple[int, int]


def _in_part(iteration: int, part: _Part) -> bool:
    """Whether *part* covers the iteration, or may."""
    return isinstance(part, str) or part[0] <= iteration <= part[1]


def _squeezed(text: str) -> str:
    return "".join(vhdl_name(text).split())


def _loop_part(index: str | None, expr: list[str] | None) -> _Part:
    """The iterations that *index* (``0``, ``N - 1 downto 0``) selects of a loop
    whose bounds are written as *expr* (the ``loop_exprs`` attr)."""
    if index is None:
        return _EVERY
    low = high = index
    if match := _RANGE_RE.fullmatch(index):
        low, high = match[1], match[3]
        if match[2].lower() == "downto":
            low, high = high, low
    if low.strip().isdecimal() and high.strip().isdecimal():
        return int(low), int(high)
    if expr is not None:
        first, last = (expr[0], expr[2]) if expr[3] == "+" else (expr[2], expr[0])
        if (_squeezed(low), _squeezed(high)) == (_squeezed(first), _squeezed(last)):
            return _EVERY
    return _SOME


def covered(binding: Binding, inst: Node, depth: int) -> list[_Part] | None:
    """The iterations of the loops around *inst* that the block of the configuration
    *binding* covers, one entry per loop; ``None`` if its blocks are not the
    outermost *depth* ones around *inst*."""
    generate = list(inst.attrs.get("generate") or ())[:depth]
    if len(binding.scopes) != depth or len(generate) != depth:
        return None
    arms = list(inst.attrs.get("arms") or ()) or [None] * depth
    exprs = iter(inst.attrs.get("loop_exprs") or ())
    out: list[_Part] = []
    for (label, index), scope, arm in zip(binding.scopes, generate, arms, strict=False):
        if label != scope.removesuffix("[]"):
            return None
        if scope.endswith("[]"):
            out.append(_loop_part(index, next(exprs, None)))
        elif index is not None and vhdl_name(index) != arm:
            return None
    return out


def _closest(found: Iterable[Binding], inst: Node) -> list[Binding]:
    """Of the bindings *found* in one block the one that names *inst* the closest,
    for each block of each configuration."""
    best: dict[tuple[Any, ...], tuple[int, Binding]] = {}
    for binding in found:
        rank = binding.rank(inst)
        key = (binding.by, binding.block, binding.scopes, binding.blocks)
        if rank is not None and (key not in best or rank < best[key][0]):
            best[key] = (rank, binding)
    return [binding for _rank, binding in best.values()]


def _iterations(inst: Node, loops: int) -> set[tuple[int, ...]] | None:
    """The iterations of the *loops* loops around *inst*, if they are known."""
    ranges = list(inst.attrs.get("loop_ranges") or ())
    if len(ranges) != loops or None in ranges:
        return None
    count = 1
    for low, high in ranges:
        count *= high - low + 1
    if count > MAX_ITERATIONS:
        return None
    return set(product(*(range(low, high + 1) for low, high in ranges)))


def _configured(found: list[Binding], inst: Node, depth: int) -> tuple[list[Binding], bool | None]:
    """Those of the configuration bindings *found* that bind some iteration of
    *inst*, and whether they leave one out (``None``: that is not known)."""
    if not found:
        return [], True
    parts = [covered(binding, inst, depth) or [] for binding in found]
    space = _iterations(inst, len(parts[0]))
    if space is None:
        every = any(all(part == _EVERY for part in held) for held in parts)
        return found, False if every else None
    out: list[Binding] = []
    left = set(space)
    for binding, held in zip(found, parts, strict=True):
        may = {at for at in space if all(map(_in_part, at, held))}
        if may:
            out.append(binding)
            if _SOME not in held:  # else it is not known which of them it binds
                left -= may
    return out, bool(left)


def added(
    found: list[tuple[Binding, Target] | None],
    bindings: Iterable[Binding],
    inst: Node,
    default: Target,
) -> list[tuple[Binding, Target] | None]:
    """What *found* (:func:`governing`) binds *inst* to, with the maps of *bindings*: the
    component configurations without an entity, ``for u : c generic map (n => 4); end for;``
    (#697). *default*: what the default binding binds to. Where it is not known which of
    them counts for *inst*, the value of each generic they map is unknown."""
    depth = len(inst.attrs.get("generate") or ())
    rows = _closest((b for b in bindings if covered(b, inst, depth) is not None), inst)
    if not rows:
        return found
    sure = len(rows) == 1 and all(part == _EVERY for part in covered(rows[0], inst, depth) or ())
    entries = tuple((f, e if sure else None) for b in rows for f, e in b.generic_map or ())
    out: list[tuple[Binding, Target] | None] = []
    for row in found:
        binding, target = row or (Binding(rows[0].by, "all", None, (), None, (default,)), default)
        ports = binding.port_map or (rows[0].port_map if sure else None)
        out.append((replace(binding, port_map=ports, rebound=entries), target))
    return out


def governing(
    inst: Node, bindings: Iterable[Binding], has_default: bool
) -> list[tuple[Binding, Target] | None]:
    """What binds the component instance *inst*, of the *bindings* for its component
    in its architecture: a binding with its target, or ``None`` for the entity of
    the component's name; several where iterations or configurations differ.
    *has_default*: whether there is such an entity (see the module docstring)."""
    rows = list(bindings)
    here = tuple(inst.attrs.get("blocks") or ())
    depth = len(inst.attrs.get("generate") or ())

    def configured(depth: int) -> list[Binding]:
        found = (b for b in rows if not b.is_specification)
        return _closest((b for b in found if covered(b, inst, depth) is not None), inst)

    def specified(depth: int) -> list[Binding]:
        found = (b for b in rows if b.is_specification and b.blocks == here[:depth])
        return _closest(found, inst)

    chosen, left_out = _configured(configured(depth), inst, depth)
    rest: list[Binding] = []
    if left_out is not False:
        rest = specified(len(here))
        if not rest and not has_default and not chosen:
            for level in range(depth - 1, -1, -1):
                if rest := configured(level) or specified(level):
                    break
    out: dict[tuple[Any, ...], tuple[Binding, Target] | None] = {}
    for binding in (*chosen, *rest):
        for target in binding.targets:
            maps = str((binding.port_map, binding.generic_map))
            out.setdefault((target, binding.by, maps), (binding, target))
    if not rest and (left_out or (left_out is None and has_default)):
        out[()] = None
    return list(out.values())
