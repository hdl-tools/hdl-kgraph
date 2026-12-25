"""The flops and the clock behind a pin of a hierarchical instance (#391, #430).

``set_false_path -to [get_pins u/q]`` names no path endpoint, so it does not waive the
crossing into the flop that drives ``u/q``; the ``sdc_pin_direction`` note says which
object does. That is each flop of the instance's own unit that drives the pin, or
reads it, directly or through plain copies and inversions
(:attr:`~hdl_kgraph.graph.synchronizers.ProcFacts.moves`: ``assign q = q_int;``), and
that captures or launches a listed or waived crossing. Of a clock pin it is the SDC
clock, and the flops of the unit that it clocks.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Container, Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, NamedTuple

if TYPE_CHECKING:
    from hdl_kgraph.graph.clocks import (
        AliasView,
        BlockNets,
        CdcIndex,
        ConstraintRow,
        Crossing,
        FalsePaths,
        PinPath,
    )
    from hdl_kgraph.graph.synchronizers import Facts

#: The flops, and the clocks, that one note lists.
MAX_NAMED = 3


class PinNote(NamedTuple):
    """One ``sdc_pin_direction`` note."""

    pattern: str
    file: str
    line: int
    role: str
    direction: str
    #: The objects that name the flops: ``u/q_reg/D``, ``u/a_q_reg``.
    flops: tuple[str, ...] = ()
    #: The pins, when *pattern* matches something else as well (#431).
    pins: tuple[str, ...] = ()
    #: The SDC clocks on the pin, when it is a clock pin.
    clocks: tuple[str, ...] = ()

    def entry(self) -> dict[str, Any]:
        """Its keys in ``unmatched_names`` after ``file`` and ``line``."""
        row: dict[str, Any] = {"role": self.role, "direction": self.direction}
        if self.flops:
            row["flop"] = self.flops[0]
        for key, count, names in (
            ("pins", "pin_count", self.pins),
            ("flops", "flop_count", self.flops if len(self.flops) > 1 else ()),
            ("clocks", "clock_count", self.clocks),
        ):
            if names:
                row[key] = list(names[:MAX_NAMED])
                if len(names) > MAX_NAMED:
                    row[count] = len(names)
        return row


def _option(role: str, query: str, names: Sequence[str]) -> str:
    from hdl_kgraph.graph.clocks import _brace

    listed = _brace(names[0]) if len(names) == 1 else f"{{{' '.join(names)}}}"
    return f"-{role} [{query} {listed}]"


def flop_options(role: str, flops: Sequence[str], count: int = 0) -> str:
    """The options naming *flops*: ``-to [get_pins u/q_reg/D]``, ``-from [get_cells
    {u/a_q_reg u/b_q_reg}]``; two for cells and data pins together. *count* is how many
    there are, with those not listed."""
    pins = [f for f in flops if f.endswith("_reg/D")]
    cells = [f for f in flops if f not in pins]
    said = [
        _option(role, query, names)
        for query, names in (("get_pins", pins), ("get_cells", cells))
        if names
    ]
    more = f", +{count - len(flops)} more" if count > len(flops) else ""
    return " and ".join(said) + more


def pin_hint(row: Mapping[str, Any]) -> str:
    """What to write in place of the pin of a ``sdc_pin_direction`` entry, ``""`` when
    nothing is known."""
    role = str(row.get("role"))
    flops = list(row.get("flops") or ([row["flop"]] if row.get("flop") else ()))
    named = flop_options(role, flops, int(row.get("flop_count", 0))) if flops else ""
    clocks = list(row.get("clocks") or ())
    if not clocks:
        return named
    more = int(row.get("clock_count", len(clocks))) - len(clocks)
    clock = _option(role, "get_clocks", clocks) + (f", +{more} more" if more > 0 else "")
    return f"{clock} for every flop on the clock" + (f", or {named}" if named else "")


def pin_direction_notes(
    constraints: Iterable[ConstraintRow],
    paths: FalsePaths,
    index: CdcIndex,
    name_of: Callable[[str], str],
    crossings: Iterable[Crossing],
    view: AliasView,
    resets: Container[tuple[str, str]],
    facts: Facts,
    blocks: Callable[[], BlockNets],
) -> list[PinNote]:
    """The ``set_false_path`` ``-from`` input pins and ``-to`` output pins of
    hierarchical instances (:attr:`FalsePaths.hier_pins`), and the ``-to`` objects that
    name clock pins alone, which waive nothing either (#430).

    A flop is named by the net it drives, with its generate blocks (*blocks*): a
    ``-to`` by its data pin (``q_reg/D``), unless each crossing it captures enters
    through its reset (in *resets*, the ``(process, net root)`` pairs of
    :func:`reset_reads`), where it and a ``-from`` name its cell. The note of an object
    in :attr:`FalsePaths.mixed_pins` (#431) names the pins. Shared by both builders."""
    from hdl_kgraph.graph.clocks import base_id, split_sdc_path

    if not paths.pin_points:
        return []
    ends = _Ends(index, name_of, crossings, view, resets, facts)
    rows = {tc_id: (file, line) for tc_id, _attrs, file, line in constraints}
    out: set[PinNote] = set()
    labels: dict[str, tuple[str, ...]] | None = None
    for key, points in sorted(paths.pin_points.items()):
        tc_id, role, pattern = key
        if tc_id not in rows:
            continue
        noted = {direction for direction, _port in paths.hier_pins.get(key, ())}
        if role == "to" and key not in paths.net_objects and all(map(ends.clock_only, points)):
            noted.add("input")
        parts = split_sdc_path(pattern)
        inst = pattern[: -(len(parts[-1]) + 1)]
        for direction in sorted(noted):
            pins = [p for p in points if p.direction == direction]
            on_clock = all(map(ends.is_clock, pins))
            flops: dict[str, bool] = {}  # net -> named by its data pin
            for pin in pins:
                for net, by_data in ends.flops(pin, role, on_clock).items():
                    flops[net] = flops.get(net, False) or by_data
            named = []
            for net, by_data in flops.items():
                if labels is None:
                    labels = {n.id: n.blocks for n in blocks().nets}
                name = ".".join((*labels.get(net, ()), name_of(net)))
                # The pattern itself when its leaf is the net's name, so the
                # hint keeps the user's own spelling (``{u:1:q}``, #373).
                cell = pattern if parts[-1] == name else f"{inst}/{name}"
                named.append(f"{cell}_reg" + ("/D" if by_data else ""))
            # A `-to` input pin is noted only where every match is a clock pin.
            mixed = key in paths.mixed_pins and (role, direction) != ("to", "input")
            on = {name for p in pins for name in paths.clock_names.get(p.root, ())}
            out.add(
                PinNote(
                    pattern,
                    *rows[tc_id],
                    role,
                    direction,
                    tuple(sorted(set(named))),
                    tuple(sorted({f"{inst}/{name_of(base_id(p.port))}" for p in pins}))
                    if mixed
                    else (),
                    tuple(sorted(on)) if on_clock else (),
                )
            )
    return sorted(out)


class _Ends:
    """The flops at the ends of the crossings, as the pins of an instance see them."""

    def __init__(
        self,
        index: CdcIndex,
        name_of: Callable[[str], str],
        crossings: Iterable[Crossing],
        view: AliasView,
        resets: Container[tuple[str, str]],
        facts: Facts,
    ) -> None:
        self._index = index
        self._name_of = name_of
        self._facts = facts
        self._launched: dict[str, set[str]] = defaultdict(set)  # launcher -> net roots
        self._captured: dict[str, bool] = {}  # capturer -> captures through its data
        self._crossed: set[str] = set()
        for sig, driver, _root, proc, _reader_root, _conf in crossings:
            root = view.find(sig)
            self._crossed.add(root)
            self._launched[driver].add(root)
            self._captured[proc] = self._captured.get(proc, False) or (proc, root) not in resets

    def _roots(self, proc: str) -> set[str]:
        """The clocks of *proc*."""
        if proc in self._index.proc_domain:
            return {self._index.proc_domain[proc][0]}
        return set(self._index.ambiguous_roots.get(proc, ()))

    def is_clock(self, pin: PinPath) -> bool:
        """Whether *pin* clocks a flop inside its instance."""
        return pin.direction == "input" and any(
            pin.root in self._roots(proc) for proc in pin.under | pin.maybe
        )

    def clock_only(self, pin: PinPath) -> bool:
        """Whether *pin* is a clock pin on whose net there is no crossing to waive."""
        return pin.root not in self._crossed and self.is_clock(pin)

    def flops(self, pin: PinPath, role: str, on_clock: bool) -> dict[str, bool]:
        """The nets of the flops behind *pin* that launch (``from``) or capture (``to``)
        a crossing -> whether by the flop's data."""
        from hdl_kgraph.graph.clocks import base_id

        ends: Container[str] = self._captured if role == "to" else self._launched
        near = set() if on_clock else self._copies(pin)
        out: dict[str, bool] = {}
        for proc in sorted(pin.own):
            clocks = self._roots(proc)
            if proc not in ends or not clocks or (on_clock and pin.root not in clocks):
                continue
            driven = {base_id(n): root for root, _c, n in self._index.drives.get(proc, ())}
            if pin.direction == "output":
                nets = driven.keys() & near
            elif on_clock:
                nets = set(driven)
            else:
                nets = self._reading(proc, near, driven)
            if role == "from":  # those that cross, or feed the logic that does
                nets = {n for n in nets if driven[n] in self._launched[proc]} or nets
            for net in nets:
                out[net] = out.get(net, False) or (role == "to" and self._captured[proc])
        return out

    def _reading(self, proc: str, near: set[str], driven: Iterable[str]) -> set[str]:
        """Those of the nets *driven* by the clocked process *proc* that it loads from,
        or under a condition on, a net in *near*."""
        from hdl_kgraph.graph.clocks import base_id

        read = {base_id(n) for _r, _c, n in self._index.reads.get(proc, ())} & near
        names = set(map(self._name_of, read))
        held = self._facts.proc(base_id(proc)) if read else None
        if not read or held is None or held.assigns is None or names & held.cond_reads:
            return set(driven) if read else set()
        targets = {lhs for lhs, _op, data, idx in held.assigns if names & {*data, *idx}}
        return {n for n in driven if self._name_of(n) in targets} or set(driven)

    def _copies(self, pin: PinPath) -> set[str]:
        """The net of *pin* and those of its unit that it copies (an output) or that
        copy it, inverted or not."""
        from hdl_kgraph.graph.clocks import base_id

        back = pin.direction == "output"
        moves: dict[str, set[str]] = defaultdict(set)
        clocked = self._index.proc_domain
        for proc in sorted(pin.own):
            if proc in clocked or proc in self._index.ambiguous:
                continue
            held = self._facts.proc(base_id(proc))
            for lhs, rhs, _inverted in held.moves if held is not None else ():
                to = self._named(self._index.drives.get(proc, ()), lhs)
                source = self._named(self._index.reads.get(proc, ()), rhs)
                if len(to) == len(source) == 1:
                    start, end = (to, source) if back else (source, to)
                    moves[start.pop()] |= end
        found = {base_id(pin.port)}
        todo = list(found)
        while todo:
            fresh = moves.get(todo.pop(), set()) - found
            found |= fresh
            todo.extend(fresh)
        return found

    def _named(self, edges: Iterable[tuple[str, float, str]], name: str) -> set[str]:
        from hdl_kgraph.graph.clocks import base_id

        return {base_id(n) for _r, _c, n in edges if self._name_of(base_id(n)) == name}
