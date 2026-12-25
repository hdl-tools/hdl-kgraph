"""SDC names whose glob is in the bits, or in or behind the ``_reg``, of a name (#705).

Synthesis names the flops of a register ``v`` ``v_reg`` (one bit), or ``v_reg[3]`` and
``v_reg_3_`` (each bit of a vector). **A pattern stands for the names that it fits, as a
list of them would**: ``v_reg*`` for all of ``v`` and ``v2``, ``v_reg[1?]`` for the bits
10 to 19 of ``v``, ``a*`` for every register whose name starts with an ``a``. The same
holds for the bits of a net (``v[?]``, ``v_?_``).

Pass 2 binds the nets of which some bit may fit. It does not know the dimensions of a
net; the analyses do, and :func:`glob_bits` tells them which bits do fit.

A tool writes the index of a bit in brackets, so brackets that hold only digits, ``?``
and ``*`` are an index (``v_reg[1?]``) and no class of characters (``v_reg_[13]_``).
"""

from __future__ import annotations

import fnmatch
import functools
import re
from collections.abc import Callable
from itertools import groupby
from math import prod
from typing import TYPE_CHECKING, NamedTuple

from hdl_kgraph.graph import clocks

if TYPE_CHECKING:
    from hdl_kgraph.graph.shapes import Shapes

#: A range of indexes for each dimension of a net.
IndexBox = tuple[tuple[int, int], ...]

#: A net of more bits is not read name by name.
_MAX_NAMES = 1 << 16

_INDEXES = r"(?:\[\s*[\d*?]+\s*\])+"
#: The bits at the end of a register's cell, each as an index. A ``?`` run of Design
#: Compiler's is short, as a longer one may hold the ``_reg`` of another register.
_CELL_BITS_RE = re.compile(rf"_[Rr][Ee][Gg](?P<bits>{_INDEXES}|(?:_[\d?]{{1,6}}_)+)$")
_NET_BITS_RE = re.compile(rf"(?<=[^\[!^])(?P<bits>{_INDEXES})$")
#: Design Compiler's bits of a net, of which one is a glob (``v_?_``).
_DC_NET_BITS_RE = re.compile(r"(?<=[A-Za-z0-9$*?\]])(?P<bits>(?:_[\d*?]+_)+)$")
#: An index with a glob, in what a tool or :data:`_DC_NET_BITS_RE` writes.
_SOME_RE = re.compile(r"\?|\d\*|\*\d|_\*")
#: ``v_reg*`` and ``v_reg_*_``: whatever register they fit, they fit with all its bits.
_ANY_BIT_RE = re.compile(r"_[Rr][Ee][Gg](?P<bits>\*+|_\*+_)$")
#: The indexes in a register's cell: behind the ``_reg``; or one with a glob, of one digit,
#: or before the end of the name.
_CELL_INDEX_RE = re.compile(
    rf"(?<=_[Rr][Ee][Gg]){_INDEXES}"
    r"|(?<=[^\[!^])(?<!_(?=\[\d\]))\[\s*(?:\d*[*?][\d*?]*|\d|\d+(?=\s*\](?:$|\[)))\s*\]"
)


class Fit(NamedTuple):
    """What an object names of a net: its *whole*, or the bits in *boxes*; ``None`` when
    these are not known."""

    whole: bool
    boxes: tuple[IndexBox, ...] | None = ()


def _bits_of(text: re.Match[str] | None) -> str | None:
    """The bits that *text* matched, if one of them is a glob other than ``[*]``."""
    if text is None or not _SOME_RE.search(text["bits"]):
        return None
    return "".join(text["bits"].split())


def every_bit(query: str, pattern: str, role: str, sep: str) -> str | None:
    """The SDC object *pattern* with ``[*]`` for its bits, if a glob is in these
    (``u/v_reg[1?]/Q`` -> ``u/v_reg[*]/Q``, ``v_reg_?_`` -> ``v_reg[*]``, ``v[?]`` ->
    ``v[*]``); else ``None``."""
    parts = clocks.split_sdc_path(pattern, sep)
    tail = ""
    if query == "pins" and len(parts) > 1 and clocks.register_pin_name(parts[-1]):
        tail = pattern[-len(parts[-1]) - 1 :]
        found = _CELL_BITS_RE.search(parts[-2])
    else:
        found = (_CELL_BITS_RE if query == "cells" else _NET_BITS_RE).search(parts[-1])
    if found is None or _bits_of(found) is None:
        return None
    return pattern[: len(pattern) - len(tail) - len(found["bits"])] + "[*]" + tail


def every_dc_bit(pattern: str) -> str | None:
    """The ``get_nets`` name *pattern* with ``[*]`` for Design Compiler's bits, if a glob
    is in these (``u/v_?_`` -> ``u/v[*]``); else ``None``."""
    found = _DC_NET_BITS_RE.search(pattern)
    if found is None or _bits_of(found) is None:
        return None
    return pattern[: found.start("bits")] + "[*]"


class CellGlob:
    """A glob for the cells of registers, other than one that
    :func:`~hdl_kgraph.graph.clocks.register_cell` reads."""

    def __init__(self, cell: str, whole: bool = False) -> None:
        #: Whether it names no register of which it fits only some bits.
        self._whole = whole
        self._pattern = _CELL_INDEX_RE.sub(
            lambda m: "".join(m[0].split()).replace("[", "[[]"), cell
        )
        self._steps = _glob_steps(self._pattern)
        #: What stands in every name that fits, as an index has no letter.
        self._parts = re.findall(r"[A-Za-z](?:[\w$]*[A-Za-z])?", self._literals())

    @property
    def is_glob(self) -> bool:
        return any(len(step) > 1 or step in "*?" for step in self._steps)

    def _literals(self) -> str:
        return "".join(step if len(step) == 1 and step not in "*?" else " " for step in self._steps)

    def fits(self, name: str, vhdl: bool) -> bool:
        """Whether the cell *name* fits."""
        return clocks.sdc_step_matches(name, self._pattern, vhdl)

    def may_fit(self, signal: str, vhdl: bool, is_vector: Callable[[], bool]) -> bool:
        """Whether a flop of the register *signal* may fit. Each index is taken for one
        of the register, as its width is not known here."""
        if self.fits(f"{signal}_reg", vhdl):
            return True
        return not self._whole and self._may_fit_bit(signal, vhdl) and is_vector()

    def _may_fit_bit(self, signal: str, vhdl: bool) -> bool:
        name, steps = f"{signal}_reg", self._steps
        parts = self._parts
        if vhdl and "\\" not in signal:
            name, steps = name.lower(), [step.lower() for step in steps]
            parts = [part.lower() for part in parts]
        if not all(part in name for part in parts):
            return False
        start = _after(steps, _closure(steps, {0}), name)
        return any(self._may_index(steps, start, *ends) for ends in ("[]", "__"))

    @staticmethod
    def _may_index(steps: list[str], start: set[int], left: str, right: str) -> bool:
        """Whether one index or several, each between *left* and *right*, may lead from
        the places *start* of the glob *steps* to its end."""
        found: set[int] = set()
        new = start
        while new:
            inside = _after(steps, new, left)
            digits: set[int] = set()
            while (
                more := {
                    at for digit in "0123456789" for at in _after(steps, inside | digits, digit)
                }
                - digits
            ):
                digits |= more
            behind = _after(steps, digits, right)
            if len(steps) in behind:
                return True
            new = behind - found
            found |= new
        return False


def _glob_steps(pattern: str) -> list[str]:
    """The characters, wildcards and classes (``[ab]``) of a glob; ``[[]`` as ``[``."""
    out: list[str] = []
    at = 0
    while at < len(pattern):
        end = at + 1
        if pattern[at] == "[":
            first = at + 1 + (pattern[at + 1 : at + 2] == "!")
            close = pattern.find("]", first + 1)
            end = close + 1 if close >= 0 else end
        step = pattern[at:end]
        out.append("[" if step == "[[]" else step)
        at = end
    return out


def _closure(steps: list[str], places: set[int]) -> set[int]:
    """*places* in a glob, with those behind the ``*`` at any of them."""
    out = set(places)
    for at in sorted(places):
        while at < len(steps) and steps[at] == "*":
            at += 1
            out.add(at)
    return out


def _after(steps: list[str], places: set[int], text: str) -> set[int]:
    """The places in the glob *steps* that *text* leads to from any of *places*."""
    for ch in text:
        found: set[int] = set()
        for at in places:
            if at == len(steps):
                continue
            step = steps[at]
            if step == "*":
                found.add(at)
            elif step in ("?", ch) or (len(step) > 1 and fnmatch.fnmatchcase(ch, step)):
                found.add(at + 1)
        places = _closure(steps, found)
    return places


@functools.lru_cache(maxsize=1024)
def cell_glob(cell: str, whole: bool = False) -> CellGlob | None:
    """The register cell name *cell* as a :class:`CellGlob`; ``None`` for a name without
    a glob, and for one that :func:`~hdl_kgraph.graph.clocks.register_cell` or
    :func:`every_bit` reads."""
    if not any(ch in cell for ch in "*?[") or "\\" in cell:
        return None
    if clocks.register_cell(cell) is not None or _CELL_BITS_RE.search(cell):
        return None
    glob = CellGlob(cell, whole)
    return glob if glob.is_glob else None


def register_glob(query: str, pattern: str, role: str, sep: str = "/") -> CellGlob | None:
    """The :class:`CellGlob` of the object *pattern*, if it may name a register as
    :func:`~hdl_kgraph.graph.clocks.register_net` reads one. A clock is on a whole
    register, so its object names only one that fits as a whole."""
    parts = clocks.register_cell_path(query, pattern, role, sep)
    whole = role in ("clock_source", clocks.MASTER_SOURCE_ROLE)
    return cell_glob(parts[-1], whole) if parts else None


def without_any_bit(cell: str) -> str | None:
    """``v_reg`` for ``v_reg*``, ``v_reg_0_`` (of a vector) for ``v_reg_*_``; ``None`` for
    another name."""
    found = _ANY_BIT_RE.search(cell)
    if found is None:
        return None
    return cell[: found.start("bits")] + ("_0_" if "_" in found["bits"] else "")


def glob_bits(query: str, pattern: str, net: str, shapes: Callable[[], Shapes]) -> Fit | None:
    """What the object *pattern*, bound to the net *net*, names of it by a glob in its
    bits or its register's name; ``None`` when it has no such glob."""
    if "?" not in pattern and "*" not in pattern and "[" not in pattern:
        return None
    name = shapes().net_name(net)
    parts = clocks.split_sdc_path(pattern, clocks.object_separator(pattern))
    if query not in clocks.REGISTER_QUERIES:
        bits = _bits_of(_NET_BITS_RE.search(parts[-1]))
        if bits is None and query == "nets":
            bits = _bits_of(_DC_NET_BITS_RE.search(parts[-1]))
            if bits and clocks.sdc_step_matches(name, parts[-1], shapes().is_vhdl(net)):
                return Fit(True)  # a net ``v_x_``
        return None if bits is None else _fit(CellGlob(f"b{bits}"), "b", net, shapes(), words=True)
    if "." not in name:  # that of a generate block, or a file's separator (#373)
        parts = [step for part in parts for step in re.split(r"\.(?![^\[]*\])", part)]
    if len(parts) > 1 and clocks.names_register_pin(parts[-1]):
        parts.pop()
    cell = parts[-1]
    if bits := _bits_of(_CELL_BITS_RE.search(cell)):
        return _fit(CellGlob(f"b{bits}"), "b", net, shapes(), words=True)
    glob = cell_glob(cell)
    if glob is None:
        return None
    if _ANY_BIT_RE.search(cell):
        return Fit(True)
    return _fit(glob, f"{name}_reg", net, shapes())


def _fit(glob: CellGlob, base: str, net: str, shapes: Shapes, words: bool = False) -> Fit:
    """What *glob* fits of the net *net*, whose bits are named *base* and an index for each
    dimension; with *words*, fewer indexes name all bits of a word, as ``k_reg[1]`` does."""
    vhdl, dims = shapes.is_vhdl(net), shapes.dimensions(net)
    if glob.fits(base, vhdl):
        return Fit(True)
    ranges: list[range] = []
    for left, right in [(None, None)] if dims is None else dims:
        if left is None or right is None:
            return Fit(False, None)
        ranges.append(range(min(left, right), max(left, right) + 1))
    if prod(map(len, ranges)) > _MAX_NAMES:
        return Fit(False, None)

    def boxes(name: str, rest: list[range], spelled: str) -> tuple[IndexBox, ...]:
        if name != base and (words or not rest) and glob.fits(name, vhdl):
            return (tuple((each[0], each[-1]) for each in rest),)
        if not rest:
            return ()
        found = [(i, boxes(name + spelled.format(i), rest[1:], spelled)) for i in rest[0]]
        out: list[IndexBox] = []
        for inner, run in groupby(found, key=lambda each: each[1]):
            at = [i for i, _inner in run]
            out += [((at[0], at[-1]), *box) for box in inner]
        return tuple(out)

    full = tuple((each[0], each[-1]) for each in ranges)
    found = dict.fromkeys(
        box for spelled in ("[{}]", "_{}_") for box in boxes(base, ranges, spelled)
    )
    return Fit(True) if ranges and full in found else Fit(False, tuple(found))
