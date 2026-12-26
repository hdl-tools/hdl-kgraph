"""The value of a constant expression of a VHDL design unit (#664): ``W-1``, ``16#1F#``,
``v'high``, ``cfg_pkg.LANES``.

A name means what the innermost declaration says: of the architecture, of its entity, of a
package that a ``use`` clause of either names. The parser keeps the constants of a unit in
``attrs["constants"]`` (:func:`hdl_kgraph.parser.vhdl_values.constants_of`), each as it is
written, and generics are parameters of the graph with the values of all instances
(:meth:`~hdl_kgraph.graph.elements.Declarations.values`). A port belongs to the entity: a
name in an index of it counts for every architecture, which may have other constants.

Everything else has no value: a signal, a function, a name of two packages, a constant
without a value in its package.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from itertools import product
from math import prod
from typing import NamedTuple

from hdl_kgraph.graph.const_expr import based_literals, eval_const_int
from hdl_kgraph.graph.elements import Decl, Declarations, Design
from hdl_kgraph.schema import Language, NodeKind

#: ``(left, right)`` of the dimensions of a net, by its id.
Dimensions = Callable[[str], "Sequence[tuple[int | None, int | None]] | None"]

_ATTRIBUTE_RE = re.compile(
    r"([a-z]\w*)\s*'\s*(left|right|low|high|length)\b(?:\s*\(\s*(\d+)\s*\))?"
)
_NAME_RE = re.compile(r"(?<![\w.'])[a-z]\w*(?:\s*\.\s*[a-z]\w*)*(?!\w)")
#: ``-1 mod 4`` is ``-(1 mod 4)``, which the evaluator reads as in Verilog.
_NEGATIVE_MOD_RE = re.compile(r"(?:^|[(,+*/-])\s*-.*\bmod\b", re.IGNORECASE | re.DOTALL)
_OPERATORS = frozenset({"mod", "and", "or", "not"})
_NETS = (NodeKind.SIGNAL, NodeKind.PORT)
_OF_ENTITY = (NodeKind.PORT, NodeKind.PARAMETER)
_MAX_DEPTH = 16
_MAX_VALUES = 64


class _Unit(NamedTuple):
    """Where a name is read: an architecture and its entity, or a package."""

    architecture: Decl | None
    entity: str
    package: Decl | None = None


class VhdlConstants:
    def __init__(self, design: Design, decls: Declarations, dimensions: Dimensions) -> None:
        self._design, self._decls, self._dimensions = design, decls, dimensions
        self._held: dict[tuple[str, str, str], frozenset[int] | None] = {}
        self._units_of: dict[tuple[str, str, bool, str], list[_Unit]] = {}

    def values(self, net: Decl, text: str, declared: bool = False) -> frozenset[int] | None:
        """The values that *text*, an expression in a unit that uses *net*, can have. With
        *declared* it is of the declaration of *net*: that of a port or generic is read in
        the entity."""
        out: set[int] = set()
        units = self._units(net)
        if declared and net.kind in _OF_ENTITY:
            units = list(dict.fromkeys(unit._replace(architecture=None) for unit in units))
        for unit in units:
            found = self._evaluate(unit, text, 0)
            if found is None:
                return None
            out |= found
        return frozenset(out) if units else None

    def _units(self, net: Decl) -> list[_Unit]:
        of = str(net.attrs.get("architecture_of") or "")
        of_entity = net.kind in _OF_ENTITY
        key = net.scope, net.file, of_entity, of
        if key not in self._units_of:
            held = [d for d in self._decls.lookup(net.scope) if d.file == net.file]
            if of_entity:
                found = [_Unit(None, d.name) for d in held if d.kind is NodeKind.ENTITY]
                if found:
                    bodies = self._design.architectures(net.scope)
                    found = [_Unit(d, net.scope) for d in bodies] or found
            else:
                found = [
                    _Unit(d, str(d.attrs.get("of_entity") or ""))
                    for d in held
                    if d.kind is NodeKind.ARCHITECTURE and of in ("", d.attrs.get("of_entity"))
                ]
            found += [_Unit(None, "", d) for d in held if d.kind is NodeKind.VHDL_PACKAGE]
            self._units_of[key] = found
        return self._units_of[key]

    # -- expressions ------------------------------------------------------------ #
    def _evaluate(self, unit: _Unit, text: str, depth: int) -> frozenset[int] | None:
        if depth > _MAX_DEPTH or '"' in text or _NEGATIVE_MOD_RE.search(text):
            return None
        text = based_literals(text.lower())
        for found in list(_ATTRIBUTE_RE.finditer(text))[::-1]:
            value = self._attribute(unit, found[1], found[2], int(found[3] or 1))
            if value is None:
                return None
            text = f"{text[: found.start()]}({value}){text[found.end() :]}"
        if "'" in text:
            return None
        names = sorted({m[0] for m in _NAME_RE.finditer(text)} - _OPERATORS)
        choices = [self._name(unit, "".join(name.split()), depth) for name in names]
        known = [held for held in choices if held is not None]
        if len(known) != len(names) or prod(map(len, known)) > _MAX_VALUES:
            return None
        plain = {name: f"x{at}" for at, name in enumerate(names)}
        text = _NAME_RE.sub(lambda name: plain.get(name[0], name[0]), text)
        out = {
            eval_const_int(text, dict(zip(plain.values(), each, strict=True)), ci=True)
            for each in product(*known)
        }
        values = frozenset(value for value in out if value is not None)
        return values if len(values) == len(out) else None

    def _attribute(self, unit: _Unit, name: str, attribute: str, place: int) -> int | None:
        """``name'attribute(place)`` of a net."""
        nets = [d for d in self._here(unit, name) if d.kind in _NETS]
        dims = self._dimensions(nets[0].id) if len(nets) == 1 else None
        if dims is None or not 0 < place <= len(dims):
            return None
        left, right = dims[place - 1]
        if left is None or right is None:
            return None
        return {
            "left": left,
            "right": right,
            "low": min(left, right),
            "high": max(left, right),
            "length": abs(left - right) + 1,
        }[attribute]

    # -- names -------------------------------------------------------------------- #
    def _here(self, unit: _Unit, name: str) -> list[Decl]:
        """What *unit* declares under *name* that is a node of the graph."""
        body = unit.architecture
        return [
            d
            for d in self._decls.lookup(name)
            if d.language is Language.VHDL
            and not d.attrs.get("unresolved")
            and (
                (unit.package is not None and d.scope == unit.package.name)
                or (unit.entity and d.scope == unit.entity and d.kind in _OF_ENTITY)
                or body is not None
                and (d.scope, d.file) == (body.name, body.file)
                and d.kind not in _OF_ENTITY
                and d.attrs.get("architecture_of") in (None, unit.entity)
            )
        ]

    def _name(self, unit: _Unit, name: str, depth: int) -> frozenset[int] | None:
        where = unit.package or unit.architecture
        key = where.id if where is not None else "", unit.entity, name
        if key not in self._held:
            self._held[key] = None  # a constant that reads itself has none
            self._held[key] = self._value(unit, name, depth)
        return self._held[key]

    def _value(self, unit: _Unit, name: str, depth: int) -> frozenset[int] | None:
        if "." in name:
            before, item = name.split(".")[-2:]
            if self._here(unit, name.split(".")[0]):  # a field of a record
                return None
            held = [d for d in self._decls.lookup(before) if d.kind is NodeKind.VHDL_PACKAGE]
            return self._of_package(held[0], item, depth) if len(held) == 1 else None
        entities = [d for d in self._decls.lookup(unit.entity) if d.kind is NodeKind.ENTITY]
        regions = [d for d in (unit.package, unit.architecture) if d is not None]
        for region in (*regions, *entities):
            constants = region.attrs.get("constants") or {}
            if name in constants:
                text = constants[name]
                return None if text is None else self._evaluate(unit, text, depth + 1)
        if here := self._here(unit, name):
            if len(here) == 1 and here[0].kind is NodeKind.PARAMETER and unit.package is None:
                return self._decls.values(unit.entity, name)
            return None
        found: dict[str, Decl] = {}
        for region in (*regions, *entities):
            for package_id, symbol in self._design.uses(region.id):
                package = self._package(package_id) if symbol.lower() in ("all", name) else None
                if package is not None and self._declares(package, name):
                    found[package.id] = package
        if len(found) != 1:
            return None
        return self._of_package(next(iter(found.values())), name, depth)

    def _package(self, package_id: str) -> Decl | None:
        name = package_id.rpartition(":")[2].rpartition(".")[2].partition("@")[0]
        held = [d for d in self._decls.lookup(name) if d.id == package_id]
        return held[0] if held and not held[0].attrs.get("unresolved") else None

    def _declares(self, package: Decl, name: str) -> bool:
        unit = _Unit(None, "", package)
        return name in (package.attrs.get("constants") or {}) or bool(self._here(unit, name))

    def _of_package(self, package: Decl, name: str, depth: int) -> frozenset[int] | None:
        if not self._declares(package, name):
            return None
        return self._name(_Unit(None, "", package), name, depth + 1)
