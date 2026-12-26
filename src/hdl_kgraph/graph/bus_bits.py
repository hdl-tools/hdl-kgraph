"""Whether a register hands several of its bits to another clock, each on a net of its
own (#570).

A synchronizer module of one bit, copied for each bit of a bus (a generate loop, an
instance array, instances by hand), reads a port of one bit. The verdict on that
crossing would be the one for a single bit, although the copies resolve in different
cycles, and the bus can be read torn. :class:`BusBits` puts the crossings into one clock
together: it follows what each reads back to the registers
(:meth:`~hdl_kgraph.graph.bit_reach.BitReach.launched`) and compares the bits.

The other way round, a register of several bits of which one gets across is no bus
(:meth:`BusBits.one_bit`, #752), whatever copies, ports and part selects are on the way.

One bit that is read several times is one bit, also where its index has no known value
(``q[ID]``). Other bits that are not known, as in a loop without known bounds, count as
several.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hdl_kgraph.graph.bit_reach import BitReach, Launched, Part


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
        #: The registers of :attr:`_taken` that a process reads through more than one bit.
        self._beside: dict[tuple[str, str], set[str]] = defaultdict(set)
        #: The parts that get across of each net on the way from a register to a reader,
        #: and the nets on the ways of each register.
        self._passed: dict[tuple[str, str], dict[str, set[Part]]] = defaultdict(
            lambda: defaultdict(set)
        )
        self._ways: dict[tuple[str, str], dict[str, set[str]]] = defaultdict(
            lambda: defaultdict(set)
        )

    def several(self, register: str, launch: str, capture: str) -> bool:
        """Whether more than one bit of the net *register*, or bits that are not
        known, get from the clock *launch* into *capture*."""
        asked = register, launch, capture
        if asked not in self._several:
            self._several[asked] = self._compare(*asked)
        return self._several[asked]

    def one_bit(self, register: str, launch: str, capture: str, single: bool = False) -> bool:
        """Whether one bit of the net *register*, and it is known which, gets from the
        clock *launch* into *capture*, and nothing reads it there beside other bits
        (#752). Not a register without a range, which is wide for its type name: a one-bit
        type stays a bus, on the safe side (#514). A *single* one is known to have one bit,
        and is one if no other bit of a net on its way gets into *capture* (#811)."""
        parts = {bits.part for bits in self._bits_of(register, launch, capture)}
        return (
            self._is_one(register, parts)
            and (
                all(
                    self._is_one(net, self._passed[launch, capture][net])
                    for net in self._ways[launch, capture][register]
                )
                if single
                else all(map(self._reach.box, parts))
            )
            and register not in self._beside[launch, capture]
            and not self._reach.is_shared_out(register)
        )

    def _is_one(self, net: str, parts: set[Part]) -> bool:
        """Whether *parts* of *net* are one bit, and it is known which."""
        boxes = {self._reach.box(part) for part in parts}
        box = next(iter(boxes)) if len(boxes) == 1 else None
        if box is None or (len(parts) > 1 and not self._reach.is_even(net)):
            return False
        return all(low == high for low, high in box)

    def _bits_of(self, register: str, launch: str, capture: str) -> set[Launched]:
        key = launch, capture
        if key not in self._taken:
            taken: dict[str, set[Launched]] = defaultdict(set)
            for proc, net in sorted(self._readers[key]):
                found = self._reach.launched(proc, net, launch)
                crossed = self._reach.crossed(proc, net, launch) if found else ()
                for held, part in crossed:
                    self._passed[key][held].add(part)
                for bits in found:
                    taken[bits.net].add(bits)
                    self._ways[key][bits.net].update(held for held, _part in crossed)
                if not self._is_one(net, self._reach.demands(proc, net)):
                    self._beside[key].update(bits.net for bits in found)
            self._taken[key] = taken
        return self._taken[key].get(register, set())

    def _compare(self, register: str, launch: str, capture: str) -> bool:
        found = self._bits_of(register, launch, capture)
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
