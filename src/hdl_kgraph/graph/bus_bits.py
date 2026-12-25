"""Whether a register hands several of its bits to another clock, each on a net of its
own (#570).

A synchronizer module of one bit, copied for each bit of a bus (a generate loop, an
instance array, instances by hand), reads a port of one bit. The verdict on that
crossing would be the one for a single bit, although the copies resolve in different
cycles, and the bus can be read torn. :class:`BusBits` puts the crossings into one clock
together: it follows what each reads back to the registers
(:meth:`~hdl_kgraph.graph.bit_reach.BitReach.launched`) and compares the bits.

One bit that is read several times is one bit, also where its index has no known value
(``q[ID]``). Other bits that are not known, as in a loop without known bounds, count as
several.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hdl_kgraph.graph.bit_reach import BitReach, Launched


class BusBits:
    """The bits that the *crossings* (as :func:`~hdl_kgraph.graph.clocks.cdc_analysis`
    lists them) take of each register."""

    def __init__(
        self, crossings: Iterable[tuple[str, str, str, str, str, float]], reach: BitReach
    ) -> None:
        self._reach = reach
        #: ``(launch clock, capture clock)`` -> the ``(process, net)`` that read there.
        self._readers: dict[tuple[str, str], set[tuple[str, str]]] = defaultdict(set)
        for net, _driver, launch, proc, capture, _conf in crossings:
            self._readers[launch, capture].add((proc, net))
        self._taken: dict[tuple[str, str], dict[str, set[Launched]]] = {}
        self._several: dict[tuple[str, str, str], bool] = {}

    def several(self, register: str, launch: str, capture: str) -> bool:
        """Whether more than one bit of the net *register*, or bits that are not
        known, get from the clock *launch* into *capture*."""
        asked = register, launch, capture
        if asked not in self._several:
            self._several[asked] = self._compare(*asked)
        return self._several[asked]

    def _compare(self, register: str, launch: str, capture: str) -> bool:
        key = launch, capture
        if key not in self._taken:
            taken: dict[str, set[Launched]] = defaultdict(set)
            for proc, net in sorted(self._readers[key]):
                for bits in self._reach.launched(proc, net, launch):
                    taken[bits.net].add(bits)
            self._taken[key] = taken
        found = self._taken[key].get(register, set())
        parts = {bits.part for bits in found}
        elements = {bits.element for bits in found}
        # `q[ID]` with several values of `ID` (#753) is one bit of the `q` of each instance.
        one = len(parts) == 1 or all(bits.own for bits in found)
        if one and len(elements) == 1 and "" not in elements:
            return False
        boxes = {self._reach.box(part) if part[1] else None for part in parts}
        if len(boxes) != 1 or (len(parts) > 1 and not self._reach.is_even(register)):
            return bool(parts)
        (box,) = boxes
        return box is None or any(low != high for low, high in box)

    def registers(self, proc: str, net: str, launch: str) -> set[tuple[str, str]]:
        """``(net, the process that writes it)`` of each register of the clock *launch*
        that *proc* reads through *net*."""
        return {(bits.net, bits.writer) for bits in self._reach.launched(proc, net, launch)}
