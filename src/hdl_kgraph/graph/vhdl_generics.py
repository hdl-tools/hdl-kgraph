"""What the generics of the unit behind a VHDL component get (#697).

An instance ``u : c generic map (w => 4)`` gives values to the generics of the component
``c``. Those that it leaves out have the default of the component, not of the entity. The
binding hands them on: by the names they share, or by its own ``generic map (n => w + 1)``,
in which ``w`` is a generic of the component. A generic of the entity that gets none has the
default of the entity.

:func:`generic_values` gives each as one expression in terms of the architecture around the
instance, the way an instance of the entity itself would write it. A value that the build does
not know becomes ``c.w``, which no reader of the overrides evaluates: a loop up to it then has
no known length, so a waiver of one iteration is not one of the others.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from hdl_kgraph.names import vhdl_identifiers, vhdl_name, vhdl_renamed

#: ``[formal, expression]`` of each association of a ``generic map``: the formal is
#: ``None`` by position, the expression ``open`` or, if it is not known, ``None``.
GenericMap = Sequence[Sequence[Any]]


def _associated(entries: GenericMap, order: Sequence[str]) -> dict[str, str | None]:
    """The expression for each generic that *entries* associate, by position in *order*;
    ``None`` for one that is not known or for a part of the generic."""
    out: dict[str, str | None] = {}
    for at, (formal, expr) in enumerate(entries):
        if formal is None:
            name = order[at] if at < len(order) else None
        else:  # ``n``, a part ``v(0)`` or a conversion ``to_int(n)``
            words = [vhdl_name(word) for word in vhdl_identifiers(formal)]
            name = next((word for word in words if word in order), next(iter(words), None))
            if name != vhdl_name(formal):
                expr = None
        if name is not None and expr != "open":
            out[name] = expr
    return out


def _written(expr: str, value: Callable[[str], str]) -> str:
    """*expr* with *value* of each name in it, in parentheses where it takes them."""

    def renamed(name: str) -> str:
        text = value(name)
        return text if text == name or text.replace(".", "").isalnum() else f"({text})"

    alone = vhdl_name(expr.strip())
    return value(alone) if vhdl_identifiers(alone) == [alone] else vhdl_renamed(expr, renamed)


def component_generics(
    declared: Iterable[Sequence[Any]], package: str | None
) -> dict[str, str | None]:
    """Name -> default of the generics *declared* by a component, ``None`` without one. A
    name of the *package* around it has no meaning at the instance: ``pk.width``."""
    defaults = {str(name): default for name, default in declared}
    if package is None:
        return defaults

    def named(name: str) -> str:
        return name if name in defaults else f"{package}.{name}"

    return {k: v and _written(v, named) for k, v in defaults.items()}


def generic_values(
    component: str,
    defaults: Mapping[str, str | None] | None,
    given: GenericMap,
    generic_map: GenericMap | None,
    rebound: GenericMap,
    generics: Sequence[str],
) -> dict[str, str]:
    """Generic of the entity -> the expression that an instance of *component* gives it.

    *defaults*: of the component (:func:`component_generics`), ``None`` if the build does
    not hold it; *given*: the generic map of the instance; *generic_map*: that of the
    binding, ``None`` without one; *rebound*: that of a configuration which adds to the
    binding; *generics*: those of the entity in order."""
    if defaults is None and len(generics) > 1:  # nor is the order of its generics
        given = [(formal, expr if formal is not None else None) for formal, expr in given]
    local = {**(defaults or {}), **_associated(given, list(defaults or generics))}

    def value(name: str) -> str:
        if name not in local and defaults is not None:
            return name
        held = local.get(name)
        return held if held is not None else f"{component}.{name}"

    out: dict[str, str] = {}
    if generic_map is None:
        out = {name: value(name) for name in generics if name in local or defaults is None}
    for entries in (generic_map or (), rebound):
        for name, expr in _associated(entries, generics).items():
            out[name] = _written(expr, value) if expr is not None else f"{component}.{name}"
    return out


def handed_on(
    name: str,
    text: str,
    generic_map: GenericMap | None,
    rebound: GenericMap,
    generics: Sequence[str],
) -> dict[str, str]:
    """The *generics* of the entity that the binding gives the component's generic *name*
    to (:func:`generic_values`), each with its expression where *name* is *text*."""
    own = {g: g for g in generics}
    maps = own if generic_map is None else _associated(generic_map, generics)
    return {
        generic: _written(expr, lambda word: text if word == name else word)
        for generic, expr in {**maps, **_associated(rebound, generics)}.items()
        if expr and name in map(vhdl_name, vhdl_identifiers(expr))
    }
