"""What the design says of a net's dimensions, of the value of an index and of
the iterations of a generate loop, for the analyses that tell the bits of a net
apart: :mod:`~hdl_kgraph.graph.bits` (clocks, #661) and
:mod:`~hdl_kgraph.graph.bit_reach` (data, #632)."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from itertools import product
from math import prod
from typing import Any

from hdl_kgraph.graph.const_expr import eval_const_int, eval_loop_range, may_wrap, split_array_dims
from hdl_kgraph.graph.elements import Decl, Declarations, Design
from hdl_kgraph.graph.selects import range_bounds
from hdl_kgraph.graph.vhdl_constants import VhdlConstants
from hdl_kgraph.names import vhdl_name
from hdl_kgraph.schema import Language

#: Iterations or elements past which a loop is not expanded.
MAX_ITERATIONS = 64
#: The values of the variables of loops in a process past which they count as not known.
MAX_VALUES = 256
WORD_RE = re.compile(r"(?<![\w.$'])[A-Za-z_]\w*")

#: The VHDL types of one bit.
_VHDL_BITS = frozenset({"std_logic", "std_ulogic", "bit"})

Env = Mapping[str, int]


def instance_loops(attrs: Mapping[str, Any]) -> dict[str, Any] | None:
    """The generate loops around the instance with *attrs*, as the ``loops`` of
    a process has them; ``None`` for none."""
    names = attrs.get("loop_vars")
    if not names:
        return None
    scopes = [str(scope) for scope in attrs.get("generate") or ()]
    return {
        "vars": names,
        "ranges": attrs.get("loop_ranges"),
        "exprs": attrs.get("loop_exprs"),
        "strides": attrs.get("loop_strides"),
        "conds": attrs.get("loop_conds"),
        "nets": {
            net: sum(scope.endswith("[]") for scope in scopes[:depth])
            for net, depth in (attrs.get("loop_nets") or {}).items()
        },
    }


class Shapes:
    """Nets, their dimensions and the constants that index them, by net id."""

    def __init__(self, design: Design, names: Callable[[Iterable[str]], Mapping[str, str]]) -> None:
        self._read_names = names
        self._names: dict[str, str] = {}
        self._decls = Declarations(design, self._name)
        self._decl: dict[str, Decl | None] = {}
        self._dims: dict[str, list[tuple[int | None, int | None]] | None] = {}
        self._constants = VhdlConstants(design, self._decls, self._dimensions)
        self._decls.vhdl_default = lambda decl, text: self._constants.values(decl, text, True)

    def _name(self, net: str) -> str:
        if net not in self._names:
            self._names.update(self._read_names([net]))
        return self._names.get(net, net)

    def net_name(self, net: str) -> str:
        return self._name(net)

    def is_vhdl(self, net: str) -> bool:
        decl = self._declared(net)
        return decl is not None and decl.language is Language.VHDL

    def dimensions(self, net: str) -> list[tuple[int | None, int | None]] | None:
        """:meth:`_dimensions`."""
        return self._dimensions(net)

    def size(self, dim: tuple[int | None, int | None]) -> int | None:
        """The number of indexes of a dimension, ``None`` when it is not known."""
        return self._size(dim)

    def _declared(self, net: str) -> Decl | None:
        if net not in self._decl:
            decls = [d for d in self._decls.lookup(self._name(net)) if d.id == net]
            self._decl[net] = decls[0] if len(decls) == 1 else None
        return self._decl[net]

    def _value(self, net: str, text: str, env: Env, declared: bool = False) -> int | None:
        """The value of an index of *net*, an expression of its unit, when it is
        the same in every instance. *declared*: of a range in its declaration."""
        found = self._values(net, text, env, declared)
        return next(iter(found)) if found is not None and len(found) == 1 else None

    def _values(
        self, net: str, text: str, env: Env, declared: bool = False
    ) -> frozenset[int] | None:
        """The values *text* has in the instances of the unit of *net*."""

        def number(word: re.Match[str]) -> str:
            scoped = word.string[: word.start()].endswith("::")  # the ``i`` of ``pk::i``
            return f"({env[word[0]]})" if word[0] in env and not scoped else word[0]

        decl = self._declared(net)
        vhdl = decl is not None and decl.language is Language.VHDL
        text = WORD_RE.sub(number, vhdl_name(text) if vhdl else text)
        if vhdl and decl is not None:
            return self._constants.values(decl, text, declared)
        if not WORD_RE.search(text):
            value = None if may_wrap(text, False) else eval_const_int(text)
            return None if value is None else frozenset({value})
        if decl is None:
            return None
        return self._decls.values(decl.scope, text)

    def _dimensions(self, net: str) -> list[tuple[int | None, int | None]] | None:
        """``(left, right)`` of each dimension of *net*, one that differs per
        instance as ``None``; ``None`` for a type that is no array of bits."""
        if net not in self._dims:
            self._dims[net] = None  # one that reads itself has none
            shape = self._decls.shape(net, False, by_block=True)
            dims: list[tuple[int | None, int | None]] | None = None
            decl = self._declared(net)
            if decl is not None and str(decl.attrs.get("type_text")).lower() in _VHDL_BITS:
                shape = "", []
            if shape is not None:
                dims = []
                for text in shape[1]:
                    left, _op, right = range_bounds(f"[{text}]")
                    if right:
                        first, last = (self._value(net, end, {}, True) for end in (left, right))
                        dims.append((first, last))
                    else:  # ``[4]`` is ``[0:3]``
                        size = self._value(net, left, {}, True)
                        dims.append((0, None if size is None else size - 1))
            self._dims[net] = dims
        return self._dims[net]

    @staticmethod
    def _size(dim: tuple[int | None, int | None]) -> int | None:
        left, right = dim
        return None if left is None or right is None else abs(left - right) + 1

    def _iterations(
        self, net: str, loops: Mapping[str, Any] | None, array: list[tuple[int, int]] | None = None
    ) -> list[dict[str, int]] | None:
        """The iterations of *loops* (and the elements of an instance *array*, as
        ``#0``, ``#1``), names resolved in the unit of *net*; ``None`` when they are
        not known or too many. One whose conditions are not known is there."""
        spec = loops or {}
        names = [str(v) for v in spec.get("vars", ())]
        ranges: list[Sequence[int]] = []
        if len(set(names)) != len(names) or "" in names:
            return None
        literal, exprs = spec.get("ranges") or (), spec.get("exprs") or ()
        strides = spec.get("strides") or ()
        for n in range(len(names)):
            bounds = tuple(literal[n]) if n < len(literal) and literal[n] else None
            if bounds is None and n < len(exprs) and exprs[n]:
                bounds = self._range(net, exprs[n])
            if bounds is not None:
                ranges.append(range(int(bounds[0]), int(bounds[1]) + 1))
            elif n < len(strides) and strides[n]:
                stepped = self.loop_values(net, strides[n])
                if stepped is None:
                    return None
                ranges.append(stepped)
            else:
                return None
        for n, bounds in enumerate(array or ()):
            names.append(f"#{n}")
            ranges.append(range(bounds[0], bounds[1] + 1))
        if prod(map(len, ranges)) > MAX_ITERATIONS:
            return None
        out: list[dict[str, int]] = []
        for values in product(*ranges):
            env = dict(zip(names, values, strict=True))
            if False not in [self._holds(net, str(c), env) for c in spec.get("conds") or ()]:
                out.append(env)
        return out

    def loop_values(self, net: str, spec: Sequence[Any]) -> list[int] | None:
        """The values that the variable of a loop with the bounds *spec*
        (:func:`hdl_kgraph.parser.loop_heads.stepped`) has in any instance of the unit of
        *net* (#797); ``None`` when they are not known, none or too many."""
        first, op, last, way, step = map(str, spec)
        ends = [self._values(net, text, {}) for text in (first, last, step)]
        out: set[int] = set()
        for a, b, by in product(*(found or () for found in ends)):
            if by <= 0:
                return None
            if way == "+":
                values = range(a, b + (op == "<="), by)
            else:
                values = range(a, b - (op == ">="), -by)
            if len(values) > MAX_VALUES:
                return None
            out.update(values)
        return sorted(out) if 0 < len(out) <= MAX_VALUES else None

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

    def _array_ranges(self, attrs: Mapping[str, Any], net: str) -> list[tuple[int, int]] | None:
        """The index ranges of the instance array with *attrs*, of the unit of
        *net*; empty for none, ``None`` when one is not known."""
        dims = split_array_dims(attrs.get("array"))
        out: list[tuple[int, int]] = []
        for text in dims or ():
            left, _op, right = range_bounds(f"[{text}]")
            a = self._value(net, left, {})
            b = self._value(net, right, {}) if right else None
            if a is None or (right and b is None):
                return None
            out.append((0, a - 1) if b is None else (a, b))
        return out

    def _elements(self, attrs: Mapping[str, Any], net: str) -> list[dict[str, int]] | None:
        """The iterations and elements (``#0``) of the instance with *attrs* that
        connects *net*; ``None`` when they are not known or too many."""
        array = self._array_ranges(attrs, net)
        if array is None:
            return None
        return self._iterations(net, instance_loops(attrs), [(min(a), max(a)) for a in array])
