"""Which registers reach the bits of a net that a process reads (#632).

The graph has one node per net, so a vector whose bits are written on different
clocks counts as written on all of them, and each reader of one bit gets a row for
every clock. :class:`BitReach` checks a row: from the parts of the net that the
reader names (``attrs["parts"]`` of a process, the expression of a connection) it
walks back through logic and ports to the registers that write *those* bits.

**A row stays unless no register of the launching clock writes a bit that is read.**
A bit is known only by a constant index, one with a parameter whose values in all
instances are known (it is then one bit for each value, #753), or a genvar of a loop with
known bounds. All else means the whole net: a run-time index,
a loop or local variable, a member of a union, what stands behind a range, and two
names of one net whose dimensions are not known to be equal.

A copy (``assign v = {b, ~a[1:0]};``) is followed bit by bit (#664) if both sides have the
same, known width and it only puts parts side by side; with any other assignment, each bit
of the target takes all of the source.

Nothing is decided, and the row stays, unless every path ends at a register or at an
input of a top module, or at a constant in a copy (#798). A bit without a writer may have
one that the graph does not record (a hierarchical name, a task of another file), and any
other constant looks the same.

This is the opposite of the rule for clocks (:mod:`~hdl_kgraph.graph.bits`): there a
bit that is not understood may be a clock of its own.
"""

from __future__ import annotations

import copy
import re
from collections import defaultdict
from collections.abc import Callable, Collection, Container, Iterable, Mapping, Sequence
from itertools import product, takewhile
from math import prod
from typing import TYPE_CHECKING, Any, NamedTuple

from hdl_kgraph.graph import clocks
from hdl_kgraph.graph.bits import BitFacts, PortRow, port_expr, split_bit_id
from hdl_kgraph.graph.elements import Decl, is_cut
from hdl_kgraph.graph.layout import Layout, Step, Steps, indexes
from hdl_kgraph.graph.selects import (
    NetExpr,
    is_read,
    moved_parts,
    nets_in,
    range_bounds,
    read_net_expr,
    split_select,
)
from hdl_kgraph.graph.shapes import MAX_ITERATIONS, MAX_VALUES, WORD_RE, Env, Shapes
from hdl_kgraph.graph.synchronizers import Facts
from hdl_kgraph.schema import Language, NodeKind

if TYPE_CHECKING:
    from hdl_kgraph.graph.path_bits import Box, Cell, Path, Spot

#: Some bits of a net: ``(net id, steps)``, the id as its reader or writer has it.
Part = tuple[str, Steps]
#: ``(alias root, part)``.
Demand = tuple[str, Part]
#: Cuts the bits of a net (its root, the bits) into pieces that are told apart.
Split = Callable[[str, Part], "list[tuple[Part, Cell]]"]
#: Launch root -> register -> processes between it and the reader.
Reached = dict[str, dict[str, int]]

#: A VHDL type that is named without a range.
_TYPE_NAME_RE = re.compile(r"[a-z]\w*(?:\s*\.\s*[a-z]\w*)*")

#: Bits of one demand looked at one by one; past it nothing is decided.
_MAX_BITS = 256


class _End(NamedTuple):
    """One connection a link stands for: the net at the instance and the part of it."""

    actual: str
    steps: Steps
    #: Whether it is that part whatever value a parameter in the select has.
    sure: bool = True


class Launched(NamedTuple):
    """Bits of a register that a process reads."""

    net: str
    #: The process that writes them.
    writer: str
    part: Part
    #: The select of the one bit that they are where it stands on a connection.
    element: str
    #: Whether it is one bit of a signal of each instance, whichever a parameter picks.
    own: bool = False


class PortOnPart(NamedTuple):
    """An input port connected to a part of a net: for each of its bits, by the index,
    the parts of that net it takes, one per connection."""

    root: str
    net: str
    bits: dict[tuple[int, ...], list[Part]]


def _under(want: Steps, target: Steps) -> Steps | None:
    """The steps of *want* behind those of *target*, a part of the same net; ``None`` when
    it is more than that part, ``()`` when it is that part or another one."""
    for one, other in zip(want, target, strict=False):
        if one == other and (one[0] or one[1] == one[2]):
            continue
        if (one[0] and other[0]) or (not one[0] and not other[0] and _disjoint((one,), (other,))):
            return ()
        return None
    return want[len(target) :] if len(want) >= len(target) else None


def _disjoint(one: Steps, other: Steps) -> bool:
    """Whether two selects of one net have no bit in common for sure."""
    for (member, low, high), (named, least, most) in zip(one, other, strict=False):
        if member or named:
            return False
        if high < least or most < low:
            return True
    return False


class BitReach(Shapes):
    """See the module. Shared by the NetworkX and SQL paths, which differ in *design*."""

    def __init__(
        self, design: BitFacts, index: clocks.CdcIndex, view: clocks.AliasView, facts: Facts
    ) -> None:
        super().__init__(design.design, design.names)
        self._read = design
        self._facts = facts
        self._rows: dict[str, list[PortRow]] | None = None
        #: The same by port, net and direction.
        self._by_net: dict[tuple[str, str, bool], list[PortRow]] | None = None
        self._copies: dict[str, frozenset[str]] = {}
        self._insts: dict[str, dict[str, Any]] = {}
        #: The values of the variables of the loops in a process.
        self._inner: dict[tuple[str, str], Sequence[int]] = {}
        self._known: dict[tuple[str, str, tuple[tuple[str, int], ...]], Steps] = {}
        self._structs: dict[str, bool] = {}
        self._layouts: dict[str, Layout | None] = {}
        self._moved: dict[str, list[tuple[NetExpr, NetExpr]]] = {}
        self._start(index, view)

    def again(self, index: clocks.CdcIndex, view: clocks.AliasView) -> BitReach:
        """The same for another *view* of the same compile (#656), with what is
        known of the design: only the walks and the nets are new."""
        other = copy.copy(self)
        other._start(index, view)
        return other

    def _start(self, index: clocks.CdcIndex, view: clocks.AliasView) -> None:
        self._index, self._view = index, view
        self._fixed: dict[str, frozenset[str]] = {}
        index.fixed_genvars = self.fixed_genvars
        self._nets = {lid: (src, dst) for lid, src, dst, _conf in view.links}
        self._ends: dict[str, list[_End]] = {}
        self._selects: dict[str, tuple[str, bool]] = {}
        self._members: dict[str, list[str]] | None = None
        self._loops: dict[str, list[dict[str, int]] | None] = {}
        self._choices: dict[tuple[str, str], list[dict[str, int]]] = {}
        self._even: dict[str, bool] = {}
        self._alike: dict[str, bool] = {}
        self._drivers: dict[str, list[str]] = {}
        self._written: dict[Demand, bool] = {}
        self._inputs: dict[str, bool] = {}
        self._met: dict[tuple[str, str, str], bool] = {}
        self._found: dict[tuple[frozenset[Demand], bool], Reached | None] = {}
        self._behind: dict[tuple[str, str, Part], frozenset[Demand]] = {}
        self._clocks: dict[Demand, bool] = {}
        self._launched: dict[tuple[str, str, str], frozenset[Launched]] = {}
        self._crossed: dict[tuple[str, str, str], frozenset[tuple[str, Part]]] = {}

    # -- parts of nets --------------------------------------------------------- #
    def _steps(self, sig: str, text: str, env: Env | None) -> Steps:
        """The steps of the select *text* of *sig* in the iteration *env*; the names
        in it are not known when that is ``None``."""
        if not text or (env is None and WORD_RE.search(text)):
            return ()
        net = clocks.base_id(sig)
        words = tuple(sorted((k, v) for k, v in (env or {}).items() if k in text))
        key = (net, text, words)
        if key not in self._known:
            self._known[key] = self._evaluate(net, text, dict(words))
        return self._known[key]

    def _evaluate(self, net: str, text: str, env: Env) -> Steps:
        decl, parts = self._one_net(net), split_select(text)
        if decl is None or parts is None:
            return ()
        out: list[Step] = []
        for part in parts:
            if part[0] == ".":
                out.append((part[1:], 0, 0))
                continue
            left, op, right = range_bounds(part)
            a = self._index_value(decl, net, left, env)
            b = self._index_value(decl, net, right, env) if op else a
            if a is None or b is None:
                break
            low, high = (a, a + b - 1) if op == "+:" else (a - b + 1, a) if op == "-:" else (a, b)
            out.append(("", min(low, high), max(low, high)))
            if op:
                break  # nothing is certain behind a range
        return tuple(out)

    def _one_net(self, net: str) -> Decl | None:
        """The declaration of *net* when its generate block, or its unit, has one
        net of the name. A process that reads the nets of two blocks holds the parts
        of both under the one name, so each of them has all of these."""
        decl = self._declared(net)
        if decl is None or decl.attrs.get("other_type"):
            return None
        return decl if self._decls.is_alone(decl) else None

    def _index_value(self, decl: Decl, net: str, text: str, env: Env) -> int | None:
        """The value of an index. A name in it is one of the unit that uses the net,
        which is known to declare it only if the net is no package's."""
        if any(word not in env for word in WORD_RE.findall(text)) and (
            not decl.scope or self._decls.is_package(decl.scope)
        ):
            return None
        return self._value(net, text, env)

    def _sizes(self, sig: str) -> list[tuple[int, int]] | None:
        """``(left, right)`` of each dimension; ``None`` when one is not known."""
        dims = None if clocks.bit_label(sig) else self._dimensions(clocks.base_id(sig))
        if dims is None:
            return None
        out = [(left, right) for left, right in dims if left is not None and right is not None]
        return out if len(out) == len(dims) else None

    def _names_of(self, root: str) -> list[str]:
        """The ids of the net *root*, all its names."""
        if self._members is None:
            self._members = defaultdict(list)
            for net in self._view.uf.nodes():
                self._members[self._view.find(net)].append(net)
        return self._members.get(root) or [root]

    def _is_even(self, root: str) -> bool:
        """Whether every name of the net has the same, known, dimensions, and the bits
        in the same places."""
        if root not in self._even:
            sizes = [self._sizes(net) for net in self._names_of(root)]
            shapes = {None if s is None else tuple(abs(a - b) for a, b in s) for s in sizes}
            known = len(shapes) == 1 and None not in shapes and not self._is_cut(root)
            decls = (self._declared(clocks.base_id(net)) for net in self._names_of(root))
            self._even[root] = known and all(d is None or self._decls.is_fixed(d) for d in decls)
        return self._even[root]

    def _is_struct(self, net: str) -> bool:
        """Whether the members of *net* lie side by side: no union, no unknown type."""
        if net not in self._structs:
            decl = self._declared(net)
            words = str(decl.attrs.get("type_text") or "").split("[")[0].split() if decl else []
            found = words[:1] == ["struct"] or (words[:1] or [""])[0].startswith("struct{")
            if not found and len(words) == 1:
                kinds = self._decls.lookup(words[0].rpartition("::")[2])
                found = len(kinds) == 1 and kinds[0].attrs.get("fields") == "struct"
            record = decl is not None and decl.language is Language.VHDL  # which has no union
            self._structs[net] = found or record or self._decls.struct(net) is not None
        return self._structs[net]

    def _is_one_struct(self, root: str) -> bool:
        """Whether every name of the net is of one and the same ``typedef`` struct, or
        VHDL type, so that a member has the same bits in each."""
        if root not in self._alike:
            nets = {clocks.base_id(net) for net in self._names_of(root)}
            kinds = {self._decls.struct(net) or self._vhdl_type(net) for net in nets}
            self._alike[root] = len(kinds) == 1 and None not in kinds and not self._is_cut(root)
        return self._alike[root]

    def _vhdl_type(self, net: str) -> str | None:
        """The name of the VHDL type of *net*, if that says all of it: a record, or an array
        with a range. VHDL lets no net of another type be connected to it or copied."""
        decl = self._declared(net)
        if decl is None or decl.language is not Language.VHDL:
            return None
        text = str(decl.attrs.get("type_text") or "").lower().strip()
        return text.rpartition(".")[2] if _TYPE_NAME_RE.fullmatch(text) else None

    def _is_declared(self, net: str) -> bool:
        """Whether *net* is a signal or port, no constant or function of its name."""
        decl = self._declared(clocks.base_id(net))
        return decl is None or not decl.attrs.get("unresolved")

    def _is_alike(self, one: str, other: str) -> bool:
        """Whether two nets are of one VHDL array type with a range of its own. Two ports
        may have a type without one, and each the range of the net on it."""
        kinds = {self._vhdl_type(clocks.base_id(net)) for net in (one, other)}
        decls = [self._declared(clocks.base_id(net)) for net in (one, other)]
        ranged = any(d is not None and d.kind is NodeKind.SIGNAL for d in decls)
        return len(kinds) == 1 and None not in kinds and ranged

    def _is_cut(self, root: str) -> bool:
        """Whether an instance that lost an `ifdef branch (#664) hands on the net *root*:
        in another compile it may be one of another unit, or connect other bits."""
        formals = {clocks.base_id(net) for net in self._names_of(root)}
        return any(is_cut(self._inst(row.inst)) for net in formals for row in self._formals(net))

    def _inst(self, inst: str) -> dict[str, Any]:
        """The attrs of an instance."""
        if inst not in self._insts:
            self._insts[inst] = self._read.attrs([inst]).get(inst, {})
        return self._insts[inst]

    def _overlap(self, root: str, one: Part, other: Part) -> bool:
        """Whether two parts of the net *root* may have a bit in common."""
        (net, steps), (net2, steps2) = one, other
        if not steps or not steps2:
            return True
        if net != net2 and not self._is_one_struct(root):
            if not self._is_even(root):
                return True
            here, there = self._offsets(net, steps), self._offsets(net2, steps2)
            if here is None or there is None:
                return True
            return all(a[0] <= b[1] and b[0] <= a[1] for a, b in zip(here, there, strict=False))
        for n, (a, b) in enumerate(zip(steps, steps2, strict=False)):
            if bool(a[0]) != bool(b[0]):
                return True
            if a[0] and a[0] != b[0]:
                return any(s[0] for s in steps[:n]) or not self._is_struct(clocks.base_id(net))
            if a[1] > b[2] or b[1] > a[2]:
                return False
        return True

    def _offsets(self, sig: str, steps: Steps) -> list[tuple[int, int]] | None:
        """The places of the indexes *steps*, from the right end of each dimension."""
        out: list[tuple[int, int]] = []
        for (member, low, high), dim in zip(steps, self._sizes(sig) or (), strict=False):
            if member:
                break
            if low < min(dim) or high > max(dim):
                return None
            ends = sorted((abs(low - dim[1]), abs(high - dim[1])))
            out.append((ends[0], ends[1]))
        return out or None

    # -- connections -------------------------------------------------------------- #
    def _connections(self, link: str) -> list[_End]:
        """The connections the select link *link* stands for."""
        if link not in self._ends:
            src, dst = self._nets[link]
            self._ends[link] = [
                *self._ends_of(src, dst, True),
                *self._ends_of(dst, src, False),
            ] or [_End(dst, ())]
        return self._ends[link]

    def _formals(self, formal: str) -> Sequence[PortRow]:
        """The connections of the port *formal* in the compile analysed."""
        if self._rows is None:
            self._rows = defaultdict(list)
            for row in self._read.ports():
                if self._view.has(row.inst, row.formal, row.net, row.expr):
                    self._rows[row.formal].append(row)
        return self._rows.get(formal, ())

    def _rows_to(self, formal: str, net: str, outward: bool) -> Sequence[PortRow]:
        """The connections of the port *formal* to the net *net*, one way."""
        if self._by_net is None:
            self._by_net = defaultdict(list)
            self._formals(formal)
            for row in (row for rows in (self._rows or {}).values() for row in rows):
                self._by_net[row.formal, row.net, row.outward].append(row)
        return self._by_net.get((formal, net, outward), ())

    def _ends_of(self, formal: str, actual: str, outward: bool) -> Iterable[_End]:
        path = clocks.ctx_path(formal)
        inst, _sep, rest = (path[-1] if path else "").partition(clocks.ELEM_SEP)
        key = rest.partition(clocks.ELEM_SEP)[0]
        for row in self._rows_to(clocks.base_id(formal), clocks.base_id(actual), outward):
            if not inst or row.inst == inst:
                for steps, sure in self._connected(row, key).items():
                    yield _End(actual, steps, sure)

    @staticmethod
    def _select(row: PortRow) -> str | None:
        """The select that *row* connects its net with, ``""`` for all of it; ``None``
        for more than a net. A net of another unit has a hierarchical name (#571)."""
        expr = port_expr(row.expr, {row.name: row.net})
        text = expr[1] + expr[2] if expr[0] == "net" else ""
        rest = text.removeprefix(row.name)
        return rest if text != rest and rest[:1] in ("", "[", ".") else None

    def _connected(self, row: PortRow, key: str) -> dict[Steps, bool]:
        """The parts of its net that the instance of *row* connects, those of the
        element *key* where it is split (``clocks.element_step``); each with whether
        it is one whatever value a parameter in the select has (#753)."""
        select = self._select(row)
        if select is None:
            return {(): True}
        attrs = self._inst(row.inst)
        if attrs.get("cut"):  # an `ifdef branch of it is not read (#664)
            return {(): False}
        array = bool(attrs.get("array"))
        if not select and not array and (sizes := self._sizes(row.net)) and len(sizes) == 1:
            return {(("", min(sizes[0]), max(sizes[0])),): True}
        chosen = self._values_of(row.net, [select])
        if not array and not attrs.get("loop_vars"):
            found = [self._steps(row.net, select, choice) for choice in chosen]
            return {steps: len(set(found)) == 1 for steps in found}
        envs = self._elements(attrs, row.net)
        if envs is None:
            return {() if array else self._steps(row.net, select, None): True}
        indexes = [i[1:-1] for i in split_select(key) or ()] if key else []
        held = [
            env
            for env in envs
            if len(indexes) != len(env)
            or all(i in ("*", str(v)) for i, v in zip(indexes, env.values(), strict=True))
        ]
        out: dict[Steps, set[int]] = defaultdict(set)
        for env, (at, choice) in product(held or envs, enumerate(chosen)):
            loops = {name: value for name, value in env.items() if name[0] != "#"}
            steps = self._steps(row.net, select, {**choice, **loops})
            part = self._element_part(row, attrs, env, bool(select), steps) if array else steps
            out[part].add(at)
        return {steps: len(places) == len(chosen) for steps, places in out.items()}

    def _element_part(
        self, row: PortRow, attrs: dict[str, Any], env: Env, select: bool, steps: Steps
    ) -> Steps:
        """What the element *env* of an instance array takes of the part *steps*:
        its slice where the part is as wide as all ports, all of it where it is as
        wide as one; between plain vectors only."""
        net, port = self._sizes(row.net), self._sizes(row.formal)
        ranges = self._array_ranges(attrs, row.net)
        if net is None or port is None or not ranges or len(net) != 1 or len(port) > 1:
            return ()
        each = abs(port[0][0] - port[0][1]) + 1 if port else 1
        low, high = 0, abs(net[0][0] - net[0][1])
        if select:
            cut = self._offsets(row.net, steps)
            if cut is None or len(steps) != 1:
                return ()
            low, high = cut[0]
        count, place = 1, 0
        for n, (left, right) in enumerate(ranges):
            size = abs(left - right) + 1
            count, place = count * size, place * size + abs(env[f"#{n}"] - right)
        if high - low + 1 == each * count:
            return indexes(net[0], low + place * each, low + (place + 1) * each - 1)
        return indexes(net[0], low, high) if high - low + 1 == each else ()

    def _through(self, root: str, want: Part, sig: str, to: str, end: _End) -> Steps:
        """The bits of *sig* that a connection to a part of a net takes the bits
        *want* of *to* from: bit by bit between two plain vectors, when the part is
        as wide as the port, else all that are connected."""
        inward = end.actual == sig
        whole = end.steps if inward else ()
        outer, inner = self._sizes(end.actual), self._sizes(to if inward else sig)
        if outer is None or inner is None or len(outer) != 1 or len(inner) != 1:
            return whole
        if len(end.steps) != 1 or len(want[1]) != 1 or (want[0] != to and not self._is_even(root)):
            return whole
        cut, asked = self._offsets(end.actual, end.steps), self._offsets(*want)
        if cut is None or asked is None or cut[0][1] - cut[0][0] != abs(inner[0][0] - inner[0][1]):
            return whole
        (low, high), (a, b) = cut[0], asked[0]
        if inward:  # bit k of the port is bit k of the part
            return indexes(outer[0], a + low, b + low)
        return indexes(inner[0], max(a, low) - low, min(b, high) - low)

    # -- processes -------------------------------------------------------------- #
    def _parts(self, proc: str) -> dict[str, Any]:
        expressions = self._index.expressions
        facts = expressions[proc] if proc in expressions else self._facts.proc(clocks.base_id(proc))
        return dict(facts.parts) if facts is not None and facts.parts else {}

    def _envs(self, proc: str, sig: str) -> Sequence[dict[str, int] | None]:
        """The iterations of its loops that *proc* stands for: those of its clock
        where it has several (``ClockBits.iterations``, #661)."""
        facts = None if proc in self._index.expressions else self._facts.proc(clocks.base_id(proc))
        chosen = self._chosen(proc, sig)
        if facts is None or not facts.loops:
            return chosen
        if proc not in self._loops:
            bits = self._view.bits
            copy = clocks.own_id(proc)
            held = bits.iterations.get(copy) if bits is not None else None
            if held is None and split_bit_id(copy)[1]:
                self._loops[proc] = None
            else:
                net = clocks.base_id(sig)
                self._loops[proc] = held or self._iterations(net, facts.loops)
        held = self._loops[proc]
        if not held:
            return [None]
        if len(held) * len(chosen) > MAX_ITERATIONS:
            return held
        return [{**choice, **env} for env in held for choice in chosen]

    def _inside(
        self,
        proc: str,
        sig: str,
        envs: Sequence[dict[str, int] | None],
        texts: Iterable[str],
    ) -> Sequence[dict[str, int] | None]:
        """The iterations *envs* of the loops around *proc*, each with those of the loops in
        it whose variables the selects *texts* name (``ProcFacts.inner_loops``, #797). Without
        those of a loop that are not known: such a select is all of the net."""
        if proc in self._index.expressions:
            return envs
        facts = self._facts.proc(clocks.base_id(proc))
        if facts is None or not facts.inner_loops:
            return envs
        names = sorted({word for text in texts for word in WORD_RE.findall(text)})
        every = [
            [(name, value) for value in values]
            for name in names
            if name in facts.inner_loops
            and (values := self._inner_values(proc, sig, name, facts.inner_loops[name]))
        ]
        if not every or len(envs) * prod(map(len, every)) > MAX_VALUES:
            return envs
        return [{**(env or {}), **dict(at)} for env in envs for at in product(*every)]

    def _inner_values(self, proc: str, sig: str, name: str, spec: Sequence[str]) -> Sequence[int]:
        """The values of the variable *name* of a loop in *proc* with the bounds *spec*."""
        key = proc, name
        if key not in self._inner:
            values: Sequence[int] | None = None
            if len(spec) == 3:  # ``foreach (net[i])``
                refs = (*self._index.reads.get(proc, ()), *self._index.drives.get(proc, ()))
                nets = {net for _root, _conf, net in refs if self._net_name(net) == spec[1]}
                sizes = self._sizes(min(nets)) if len(nets) == 1 else None
                if sizes is not None and int(spec[2]) < len(sizes):
                    ends = sizes[int(spec[2])]
                    values = range(min(ends), max(ends) + 1)
            else:
                values = self.loop_values(clocks.base_id(sig), spec)
            self._inner[key] = values or ()
        return self._inner[key]

    def _chosen(self, proc: str, sig: str) -> list[dict[str, int]]:
        """The values that the parameters in the selects of *proc* have in the instances
        of its unit (#753): each combination of those with several, else ``[{}]``."""
        net = clocks.base_id(sig)
        decl = self._declared(net)
        key = proc, "" if decl is None else decl.scope
        if key not in self._choices:
            parts = self._parts(proc)
            texts = {t for k in "rwe" for held in parts.get(k, {}).values() for t in held}
            for _name, onto, sources in parts.get("a", ()):
                texts.update(onto, *sources.values())
            self._choices[key] = self._values_of(net, texts)
        return self._choices[key]

    # -- generate loops ----------------------------------------------------------- #
    def fixed_genvars(self, proc: str) -> frozenset[str]:
        """The variables of the generate loops around *proc* in the indexes of its
        assignments (``ProcFacts.loop_parts``), if no two iterations use the same bit of
        a net (#773): then ``w[3-g]`` is one bit of ``w`` in each iteration and no
        multiplexer. None if the loops, an index or a range are not known or not the
        same in all instances, or an index is out of the range."""
        if proc not in self._fixed:
            facts = self._facts.proc(clocks.base_id(proc))
            held = facts.loop_parts if facts is not None else {}
            apart = bool(held) and self._are_apart(proc, held["nets"], held["loops"])
            self._fixed[proc] = frozenset(held["loops"]["vars"]) if apart else frozenset()
        return self._fixed[proc]

    def _are_apart(
        self, proc: str, parts: Mapping[str, Sequence[str]], loops: Mapping[str, Any]
    ) -> bool:
        """Whether the *parts* of the nets of *proc* are others in each iteration."""
        nets: dict[str, set[str]] = defaultdict(set)
        for refs in (self._index.reads, self._index.drives):
            for _root, _conf, sig in refs.get(proc, ()):
                nets[self._net_name(sig)].add(clocks.base_id(sig))
        for name, texts in parts.items():
            if len(nets[name]) != 1:
                return False
            (net,) = nets[name]
            # Each iteration of the outer loops that declare the net has its own.
            own = loops["vars"][: (loops.get("nets") or {}).get(name, 0)]
            seen: list[tuple[Env, Steps]] = []
            for env in (envs := self._iterations(net, loops) or ()):
                here = [self._bits_at(net, text, env) for text in texts]
                for steps in here:
                    if steps is None or any(
                        all(env[v] == other[v] for v in own) and not _disjoint(steps, there)
                        for other, there in seen
                    ):
                        return False
                seen.extend((env, steps) for steps in here if steps is not None)
            if not envs:
                return False
        return True

    def _bits_at(self, net: str, text: str, env: Env) -> Steps | None:
        """What the select *text* of *net* names in the iteration *env*, ``None`` if it
        is not known or not within the net."""
        if not text:
            return ()
        decl, sizes = self._one_net(net), self._sizes(net)
        steps = self._steps(net, text, env)
        if decl is None or sizes is None or not self._decls.is_fixed(decl):
            return None
        if len(steps) != len(split_select(text) or ()):
            return None
        indexes = list(takewhile(lambda step: not step[0], steps))
        within = len(indexes) <= len(sizes) and all(
            min(dim) <= low and high <= max(dim)
            for (_member, low, high), dim in zip(indexes, sizes, strict=False)
        )
        return steps if within else None

    def _values_of(self, net: str, selects: Iterable[str]) -> list[dict[str, int]]:
        """:meth:`_chosen` for *selects* in the unit of *net*. ``[{}]``, too, for a
        parameter without known values: then the parts that it selects are not known."""
        decl = self._declared(net)
        texts = [text for text in selects if WORD_RE.search(text)]
        if (
            not texts
            or decl is None
            or not decl.scope
            or decl.language is Language.VHDL
            or self._decls.is_package(decl.scope)
        ):
            return [{}]
        out: list[dict[str, int]] = [{}]
        for name in sorted({word for text in texts for word in WORD_RE.findall(text)}):
            found = self._decls.choices(decl.scope, name, texts)
            out = [{**env, name: value} for env in out for value in found] if found else out
            if len(out) > MAX_ITERATIONS:
                return [{}]
        return out

    def _net_name(self, sig: str) -> str:
        held = self._facts.net(clocks.base_id(sig))
        return "" if held is None else held.name

    def _is_loop_variable(self, proc: str, sig: str) -> bool:
        """Whether *sig* is no net, but the variable of a generate loop around *proc*."""
        name = clocks.base_id(sig)
        if not name.startswith("unresolved:") or proc in self._index.expressions:
            return False
        facts = self._facts.proc(clocks.base_id(proc))
        return facts is not None and name.rpartition(".")[2] in facts.loops.get("vars", ())

    def _demands(
        self, proc: str, root: str | None, envs: Sequence[dict[str, int] | None] | None = None
    ) -> set[Demand]:
        """What *proc* reads, of the net *root* or of all; in the iterations *envs*
        only, if given."""
        parts = self._parts(proc)
        out: set[Demand] = set()
        for held, _conf, sig in self._index.reads.get(proc, ()):
            if (root is not None and held != root) or self._is_loop_variable(proc, sig):
                continue
            name = self._net_name(sig)
            texts = parts.get("r", {}).get(name)
            if texts is None:
                out.add((held, (sig, ())))
                continue
            around = self._envs(proc, sig) if envs is None else envs
            for text in (*texts, *parts.get("e", {}).get(name, ())):
                out.update(
                    (held, (sig, self._steps(sig, text, env)))
                    for env in self._inside(proc, sig, around, [text])
                )
        return out

    def demands(self, proc: str, root: str) -> set[Part]:
        """The parts of the net *root* that *proc* reads, also a select link."""
        if proc not in self._index.links:
            every = self._demands(proc, root)
            return {part for held, part in every if not self._is_clock(held, part)}
        sig = self._nets[proc][0]
        if self._index.links[proc][0] != root:
            return set()
        return {(sig, end.steps if end.actual == sig else ()) for end in self._connections(proc)}

    def port_on_part(self, link: str) -> PortOnPart | None:
        """The port, a plain vector, that the select link *link* hands a net on to."""
        if link not in self._index.links:
            return None
        sig, to = self._nets[link]
        root, sizes, ends = self._index.links[link][1], self._sizes(to), self._connections(link)
        if sizes is None or len(sizes) != 1 or any(end.actual != sig for end in ends):
            return None
        low, high = sorted(sizes[0])
        if high - low >= _MAX_BITS:
            return None
        return PortOnPart(
            root,
            to,
            {
                (bit,): [
                    (sig, self._through(root, (to, (("", bit, bit),)), sig, to, end))
                    for end in ends
                ]
                for bit in range(low, high + 1)
            },
        )

    def is_even(self, root: str) -> bool:
        """:meth:`_is_even`."""
        return self._is_even(root)

    def place(self, sig: str, bit: tuple[int, ...]) -> tuple[int, ...] | None:
        """The place of the bit with the indexes *bit* of *sig*, one per dimension
        from its right end, which is the same for all names of an even net."""
        sizes = self._sizes(sig)
        if sizes is None or len(sizes) != len(bit):
            return None
        found = self._offsets(sig, tuple(("", index, index) for index in bit))
        return None if found is None else tuple(low for low, _high in found)

    # -- copies, bit by bit (#664) ------------------------------------------------ #
    def _layout(self, sig: str) -> Layout | None:
        """How the bits of *sig* lie; ``None`` when that is not known."""
        sizes = self._sizes(sig)
        if sizes is not None:
            return Layout(tuple(sizes))
        net = clocks.base_id(sig)
        if clocks.bit_label(sig) or self._one_net(net) is None:
            return None
        if net not in self._layouts:
            self._layouts[net] = self._decls.layout(net)
        return self._layouts[net]

    def _span(self, part: Part) -> tuple[int, int] | None:
        """The bits *part* of its net, counted from the right over all its dimensions and
        members; ``None`` when they are not known or do not lie side by side."""
        layout = self._layout(part[0])
        return None if layout is None else layout.span(part[1])

    def _parts_in(self, sig: str, low: int, high: int) -> list[Part]:
        """The parts of the net *sig* that are its bits *low* to *high* (:meth:`_span`)."""
        layout = self._layout(sig)
        return [(sig, steps) for steps in (layout.parts(low, high) if layout else [()])]

    def _laid_out(
        self, expr: NetExpr, nets: Mapping[str, set[str]], env: Env | None
    ) -> list[tuple[str, int, int]] | None:
        """The nets that make up *expr*, the rightmost first, each with the lowest of its
        bits and their number; a constant has no net. ``None`` when it does more than put
        nets side by side, or a width is not known."""
        out: list[tuple[str, int, int]] = []
        for part in reversed(moved_parts(expr) or ()):
            if part[0] == "constant":
                if not part[1]:
                    return None
                out.append(("", 0, part[1]))
                continue
            sigs = nets.get(part[1], set())
            sig = next(iter(sigs), "")
            decl = self._declared(clocks.base_id(sig)) if sig else None
            if decl is not None and not self._decls.is_fixed(decl):
                return None
            steps = self._steps(sig, part[2], env) if sig else ()
            if len(sigs) != 1 or len(steps) != len(split_select(part[2]) or ()):
                return None
            if self._is_backwards(sig, part[2], env):
                return None
            span = self._span((sig, steps)) if sig else None
            if span is None:
                return None
            out.append((sig, span[0], span[1] - span[0] + 1))
        return out or None

    def _is_backwards(self, sig: str, select: str, env: Env | None) -> bool:
        """Whether *select* has a range against the direction of its dimension."""
        layout, done = self._layout(sig), 0
        for step in split_select(select) or ():
            if layout is None:
                return False
            if step[0] == ".":
                layout, done = dict(layout.fields or ()).get(step[1:]), 0
                continue
            first, op, last = range_bounds(step)
            if op == ":" and done < len(layout.dims):
                left, right = layout.dims[done]
                ends = [self._steps(sig, f"[{text}]", env) for text in (first, last)]
                (_, a, _), (_, b, _) = ends[0][0], ends[1][0]
                if a != b and (a > b) != (left > right):
                    return True
            done += 1
        return False

    def _moves(self, proc: str) -> list[tuple[NetExpr, NetExpr]]:
        """What *proc* copies, inverted or not: ``(target, source)``, without a target
        that it also makes in another way."""
        expressions = self._index.expressions
        proc = proc if proc in expressions else clocks.base_id(proc)
        if proc not in self._moved:
            facts = expressions[proc] if proc in expressions else self._facts.proc(proc)
            out: list[tuple[NetExpr, NetExpr]] = []
            # The names each target is made of; ``!v`` is one bit made of all of ``v``.
            made: dict[str, set[str]] = defaultdict(set)
            other: set[str] = set()
            if facts is not None:
                # The copies of a VHDL process are all that it does (#796).
                whole = facts.language == Language.VHDL.value
                for lhs, op, data, _index in () if whole else facts.assigns or ():
                    made[lhs].update(data)
                    if op not in ("copy", "invert"):
                        other.add(lhs)
                for to, of in dict.fromkeys(facts.copies):
                    out.append((read_net_expr(to), read_net_expr(of)))
            for target, source in out:
                for name, _select in nets_in(target):
                    made[name] -= {held for held, _select in nets_in(source)}
            other.update(name for name, left in made.items() if left)
            self._moved[proc] = [
                (target, source)
                for target, source in out
                if made and other.isdisjoint(name for name, _select in nets_in(target))
            ]
        return self._moved[proc]

    def _copied(self, proc: str, root: str, want: Part) -> set[Demand] | None:
        """The bits that *proc* copies to the bits *want* of the net *root*: ``assign v =
        {b, a};`` makes ``v[0]`` of ``a`` only, and none of the nets if constants stand at
        all of them. ``None`` when that is not certain: only for a copy or an inversion of
        parts side by side, both sides as wide."""
        if not self._moves(proc):
            return None
        drives: dict[str, set[str]] = defaultdict(set)
        reads: dict[str, set[str]] = defaultdict(set)
        roots: dict[str, str] = {}
        for ends, nets in ((self._index.drives, drives), (self._index.reads, reads)):
            for held, _conf, sig in ends.get(proc, ()):
                nets[self._net_name(sig)].add(sig)
                roots[sig] = held
        onto = {sig for sigs in drives.values() for sig in sigs if roots[sig] == root}
        # The bits asked for have the same places in each name of the net.
        alike = onto == {want[0]} or self._is_even(root) or self._is_one_struct(root)
        asked = self._span(want) if alike else None
        here = {self._net_name(sig) for sig in onto}
        made = {name for to, _of in self._moves(proc) for name, _select in nets_in(to)}
        if asked is None or not onto or not made.issuperset(here):
            return None
        low, high = asked
        envs = self._envs(proc, min(onto))
        if proc in self._index.expressions:  # of an instance, maybe in a loop
            attrs = self._inst(clocks.base_id(proc))
            outward = proc.split(clocks.EXPR_SEP)[2] == "o"
            net = min(onto) if outward else min(set().union(*reads.values()))
            envs = [None] if attrs.get("array") else self._elements(attrs, net) or [None]
        out: set[Demand] = set()
        constant: set[int] = set()  # the bits asked for that are one (#786)
        for to, of in self._moves(proc):
            if of[0] == "constant" or here.isdisjoint(name for name, _select in nets_in(to)):
                continue
            for env in envs:
                left, right = self._laid_out(to, drives, env), self._laid_out(of, reads, env)
                if left is None or right is None:
                    return None
                if sum(part[2] for part in left) != sum(part[2] for part in right):
                    return None
                place = 0
                for sig, first, width in left:
                    a, b = max(low, first), min(high, first + width - 1)
                    if sig in onto and a <= b:
                        sources = self._at(right, place + a - first, place + b - first)
                        out.update((roots[part[0]], part) for part in sources)
                        if not sources:
                            constant.update(range(a, b + 1))
                    place += width
        return out if out or len(constant) == high - low + 1 else None

    def _copied_fields(self, proc: str, root: str, want: Part) -> set[Demand] | None:
        """:meth:`_copied` of a VHDL net whose layout is not known: ``t <= s;`` makes the
        field ``t.a`` of ``s.a`` if both are of one type, and ``t <= (a => x, b => y);`` of
        ``x``. ``None`` when a value that may make the bits is not known."""
        moves = self._moves(proc)
        if not moves or not want[1] or not self.is_vhdl(clocks.base_id(want[0])):
            return None
        if proc in self._index.expressions:
            return None
        drives = [(self._net_name(sig), sig, held) for held, _c, sig in self._index.drives[proc]]
        onto = {sig for _name, sig, held in drives if held == root}
        if onto != {want[0]} and not self._is_one_struct(root):
            return None
        reads: dict[str, set[Demand]] = defaultdict(set)
        for held, _conf, sig in self._index.reads.get(proc, ()):
            reads[self._net_name(sig)].add((held, (sig, ())))
        here = {name for name, sig, _held in drives if sig in onto}
        out: set[Demand] = set()
        for (to, of), env in product(moves, self._envs(proc, min(onto))):
            if to[0] != "net":
                return None
            if to[1] not in here:
                continue
            target = self._steps(min(onto), to[2], env)
            if len(target) != len(split_select(to[2]) or ()):
                return None
            rest = _under(want[1], target)
            if rest is not None and not rest and target != want[1][: len(target)]:
                continue  # another field
            if not is_read(of):
                return None
            moved = moved_parts(of) is not None  # else logic: of all that it reads
            for name, select in nets_in(of):
                if len(reads[name]) != 1:
                    return None
                ((held, (sig, _all)),) = reads[name]
                # An index, or the argument of a function: ``f(a)`` looks like a net.
                for word in WORD_RE.findall(select):
                    out |= {part for part in reads.get(word, ()) if self._is_declared(part[0])}
                steps = self._steps(sig, select, env)
                known = moved and bool(rest) and len(steps) == len(split_select(select) or ())
                whole = not steps and not target
                if known and rest and (rest[0][0] or whole and self._is_alike(sig, want[0])):
                    steps = (*steps, *rest)
                out.add((held, (sig, steps)))
        return out or None

    def _at(self, parts: list[tuple[str, int, int]], low: int, high: int) -> list[Part]:
        """What stands at the places *low* to *high* of *parts* (:meth:`_laid_out`), less
        the constants."""
        out: list[Part] = []
        place = 0
        for sig, first, width in parts:
            a, b = max(low, place), min(high, place + width - 1)
            if sig and a <= b:
                out += self._parts_in(sig, first + a - place, first + b - place)
            place += width
        return out

    # -- the ways between two registers (#692) ---------------------------------- #
    def box(self, part: Part) -> Box | None:
        """The places of the bits *part*, from the right end of each dimension of its
        net; ``None`` when they are not known."""
        sizes = self._sizes(part[0])
        if sizes is None:
            return None
        found = self._offsets(part[0], part[1]) if part[1] and not part[1][0][0] else []
        if found is None:
            return None
        return (*found, *((0, abs(left - right)) for left, right in sizes[len(found) :]))

    def part(self, part: Part, box: Box) -> Part:
        """The bits of *part* at the places *box*."""
        steps = [
            indexes(dim, low, high)[0]
            for dim, (low, high) in zip(self._sizes(part[0]) or (), box, strict=True)
        ]
        members = [n for n, step in enumerate(part[1]) if step[0]]
        return part[0], (*steps, *(part[1][members[0] :] if members else ()))

    def paths(
        self,
        launcher: str,
        net: str,
        readers: Iterable[str],
        split: Split,
        tracked: Container[str],
        limit: int,
    ) -> set[Path] | None:
        """Every way from the register *launcher* over the net *net* to the registers
        *readers*, by the pieces into which *split* cuts the bits of a net; ``None`` when
        they are not all known, or more than *limit*. A way names the nets *tracked*."""
        from hdl_kgraph.graph.path_bits import Path

        ways: dict[Part, set[tuple[Spot, frozenset[Spot]]] | None] = {}
        out: set[Path] = set()
        for proc in readers:
            sigs = [sig for held, _conf, sig in self._index.reads.get(proc, ()) if held == net]
            if not sigs:
                return None
            for env in self._envs(proc, sigs[0]):
                to = self._captured(proc, env, split) or {None}
                for root, want in sorted(self._demands(proc, net, [env])):
                    if self._is_clock(root, want):
                        continue  # such as its own clock pin (#688)
                    for part, cell in split(net, want):
                        if part not in ways:
                            start = (net, part, cell)
                            ways[part] = self._ways(launcher, start, split, tracked, limit)
                        found = ways[part]
                        if found is None or len(out) + len(found) * len(to) > limit:
                            return None
                        out.update(
                            Path((net, cell), launch, capture, passed)
                            for launch, passed in found
                            for capture in to
                        )
        return out

    def _captured(self, proc: str, env: dict[str, int] | None, split: Split) -> set[Spot | None]:
        """The bits that *proc* writes in the iteration *env*."""
        written = self._parts(proc).get("w", {})
        out: set[Spot | None] = set()
        for root, _conf, sig in self._index.drives.get(proc, ()):
            for text in written.get(self._net_name(sig), ("",)):
                part = (sig, self._steps(sig, text, env))
                out.update((root, cell) for _piece, cell in split(root, part))
        return out

    def _ways(
        self,
        launcher: str,
        start: tuple[str, Part, Cell],
        split: Split,
        tracked: Container[str],
        limit: int,
    ) -> set[tuple[Spot, frozenset[Spot]]] | None:
        """The bits that *launcher* writes, each with the *tracked* nets on the way from
        them to the bits *start*, a net's root, its part and its piece."""
        out: set[tuple[Spot, frozenset[Spot]]] = set()
        net, part, cell = start
        first = (net, part, cell, frozenset({(net, cell)} if net in tracked else ()))
        seen, todo = {first}, [first]
        while todo:
            root, want, at, passed = todo.pop()
            if len(seen) > limit or not self._is_covered(root, want):
                return None
            for proc in self._writers(root):
                if not self._writes(proc, root, want):
                    continue
                if proc == launcher:
                    out.add(((root, at), passed))
                    continue
                if proc in self._index.proc_domain:
                    continue  # another register
                before = self._before(proc, root, want)
                if proc in self._index.ambiguous or not before:
                    return None  # a value that the graph does not know, or a constant
                for source, held in before:
                    for piece, spot in split(source, held):
                        more = passed | {(source, spot)} if source in tracked else passed
                        state = (source, piece, spot, more)
                        if state not in seen:
                            seen.add(state)
                            todo.append(state)
        return out

    def reached(self, proc: str, root: str, data: bool = False) -> Reached | None:
        """The registers that write the bits of *root* that *proc* reads, by their
        clock, each with the number of processes on the way; ``None`` when that is
        not decided. With *data*, a bit that is a clock is none of them (#688)."""
        if proc in self._index.links or proc in self._index.expressions:
            return None
        demand = frozenset(self._demands(proc, root))
        if not demand:
            return None
        if (demand, data) not in self._found:
            self._found[demand, data] = self._walk(demand, data)
        return self._found[demand, data]

    # -- the bits that a register hands on (#570) ------------------------------- #
    def launched(self, proc: str, root: str, launch: str = "") -> frozenset[Launched]:
        """The registers of the clock *launch*, or of any, that the bits of the net *root*
        are made of which *proc* reads."""
        key = proc, root, launch
        if key not in self._launched:
            found: set[Launched] = set()
            todo = [(root, part, "") for part in self.demands(proc, root)]
            seen = set(todo)
            while todo:
                net, want, link = todo.pop()
                for writer in self._writers(net):
                    if not self._writes(writer, net, want):
                        continue
                    held = self._index.proc_domain.get(writer)
                    if held is not None:
                        if launch in ("", held[0]):
                            element, own = self._one_element(link, want) if link else ("", False)
                            found.add(Launched(net, writer, want, element, own))
                    elif writer not in self._index.ambiguous:
                        by = writer if writer in self._index.links else ""
                        behind = self._before(writer, net, want)
                        before = {(*each, by) for each in behind} - seen
                        seen |= before
                        todo += sorted(before)
            self._launched[key] = frozenset(found)
            self._crossed[key] = frozenset((net, part) for net, part, _link in seen)
        return self._launched[key]

    def crossed(self, proc: str, root: str, launch: str = "") -> frozenset[tuple[str, Part]]:
        """The nets on the way that :meth:`launched` goes, from *root* to the registers,
        each with a part of it that *proc* reads (#811)."""
        self.launched(proc, root, launch)
        return self._crossed[proc, root, launch]

    def takes(self, reader: str, root: str, register: str, clock: str) -> bool:
        """Whether *reader* reads a bit of the net *root* that is made of one that the
        *register* of *clock* writes."""
        return any(bits.writer == register for bits in self.launched(reader, root, clock))

    def copied_from(self, proc: str, root: str, reader: str) -> set[str] | None:
        """The nets of which *proc* copies the bits of the net *root* that *reader* reads;
        ``None`` when it is no such copy."""
        found = [self._copied(proc, root, part) for part in self.demands(reader, root)]
        return None if None in found else {net for held in found for net, _part in held or ()}

    def is_tied(self, proc: str, root: str) -> bool:
        """Whether every bit of the net *root* that *proc* reads is a constant in a copy or a
        concatenation (#786): ``w[0]`` behind ``assign w = {s, 1'b1};``, also through ports
        and further copies."""
        todo = [(root, part) for part in self.demands(proc, root)]
        seen = set(todo)
        tied = bool(todo)
        while todo and tied:
            net, want = todo.pop()
            writers = [w for w in self._writers(net) if self._writes(w, net, want)]
            tied = bool(writers)
            for writer in writers:
                if writer in self._index.proc_domain or writer in self._index.ambiguous:
                    return False
                behind = self._before(writer, net, want)
                if not behind and not self._is_constant(writer, net, want):
                    return False
                todo += sorted(behind - seen)
                seen |= behind
        return tied

    def is_unplaced_copy(self, proc: str, root: str, reader: str) -> bool:
        """Whether *proc* only puts nets side by side in the net *root*, and which of them
        the bits are that *reader* reads is not known (#765)."""
        made = {name for to, _of in self._moves(proc) for name, _select in nets_in(to)}
        drives = self._index.drives.get(proc, ())
        return (
            bool(made)
            and any(held == root and self._net_name(sig) in made for held, _conf, sig in drives)
            and self.copied_from(proc, root, reader) is None
        )

    def sources_of(self, root: str, parts: Iterable[Part]) -> dict[str, dict[str, set[Part]]]:
        """What writes the bits *parts* of the net *root*, each with the bits that it makes
        them of, by net; none of them for a register."""
        out: dict[str, dict[str, set[Part]]] = {}
        for writer in self._writers(root):
            for want in parts:
                if self._writes(writer, root, want):
                    behind = out.setdefault(writer, defaultdict(set))
                    if writer not in self._index.proc_domain:
                        for net, part in self._before(writer, root, want):
                            behind[net].add(part)
        return out

    def in_turns(self, proc: str, sources: Collection[str]) -> bool:
        """Whether the generate loops around *proc* have or may have several iterations,
        each with a net of its own for one of *sources* (#812): ``logic p; ... assign
        w[i] = p;``."""
        if proc in self._index.expressions:
            return False
        facts = self._facts.proc(clocks.base_id(proc))
        depths = facts.loops.get("nets") if facts is not None else None
        if facts is None or not depths:
            return False
        reads = [sig for held, _conf, sig in self._index.reads.get(proc, ()) if held in sources]
        own = max((depths.get(self._net_name(sig), 0) for sig in reads), default=0)
        if not own:
            return False
        names = [str(name) for name in facts.loops["vars"][:own]]
        envs = self._envs(proc, reads[0])
        turns = {tuple(env[name] for name in names) if env else None for env in envs}
        return len(turns) > 1 or None in turns

    def is_shared_out(self, root: str) -> bool:
        """Whether an instance array has a port of one bit that is a name of the net
        *root*, and another name of it has more bits or a type that is not known: its
        elements take a bit each, although no select says so (``t q; sync u [3:0] (.d(q));``
        with a type ``t``)."""
        names = set(self._names_of(root))
        nets = {clocks.base_id(name) for name in names}
        if all(self._sizes(name) == [] for name in names):
            return False
        for formal in sorted(nets):
            held = self._facts.net(formal)
            if held is None or not held.port or held.wide:
                continue
            rows = [row for net in nets for row in self._rows_to(formal, net, False)]
            attrs = self._read.attrs([r.inst for r in rows]) if rows else {}
            if any(attrs.get(r.inst, {}).get("array") for r in rows):
                return True
        return False

    def link_element(self, link: str) -> tuple[str, ...] | None:
        """The indexes of the one element that the select link *link* takes of its net, or
        ``None``."""
        parts = self.demands(link, self._index.links[link][0])
        steps = next(iter(parts))[1] if len(parts) == 1 else ()
        known = bool(steps) and all(not member and low == high for member, low, high in steps)
        return tuple(str(low) for _member, low, _high in steps) if known else None

    def _one_element(self, link: str, part: Part) -> tuple[str, bool]:
        """The text on the connection *link* when it is one bit, *part* of its net:
        ``q[1]``, also where the net has no known size. An index without a known value
        (``q[ID]``) counts on a signal of the same unit only, since each instance of the
        unit hands one bit of its own signal on; else ``""``. Then whether it counts so."""
        if link not in self._selects:
            self._selects[link] = self._one_select(link)
        select, own = self._selects[link]
        if own or len(split_select(select) or ()) == len(part[1]):
            return select, own and bool(select)
        return "", False

    def _one_select(self, link: str) -> tuple[str, bool]:
        """The select on the connection *link* to a port of one bit, and whether it is of
        a signal of the same unit; ``""`` in a loop, on an array or without a select."""
        src, dst = self._nets[link]
        formal, decl = clocks.base_id(dst), self._declared(clocks.base_id(src))
        rows = self._rows_to(formal, clocks.base_id(src), False)
        path = clocks.ctx_path(dst)
        if path:
            rows = [r for r in rows if r.inst == clocks.step_id(path[-1])]
        held = self._facts.net(formal)
        if len(rows) != 1 or decl is None or held is None or held.wide:
            return "", True
        attrs = self._read.attrs([rows[0].inst]).get(rows[0].inst, {})
        select = self._select(rows[0]) or ""
        if not split_select(select) or attrs.get("array") or attrs.get("loop_vars"):
            return "", True
        return select, decl.kind is NodeKind.SIGNAL and not decl.attrs.get("hier")

    # -- clocks read as data (#688) ----------------------------------------------- #
    def reads_data(self, proc: str, root: str) -> bool:
        """Whether *proc* may read a bit of the net *root* that is no clock."""
        return any(not self._is_clock(held, part) for held, part in self._demands(proc, root))

    def _is_clock(self, root: str, part: Part) -> bool:
        """Whether *part* of a net of which bits are clocks holds these only."""
        clocks_ = self._index.clock_parts.get(root)
        if not clocks_:
            return False
        if (root, part) not in self._clocks:
            sig, steps = part
            pins = [(net, self._steps(net, select, {})) for net, select in clocks_]
            each = self._single_bits(sig, steps)
            self._clocks[root, part] = bool(each) and all(
                any(self._holds_bit(root, pin, (sig, bit)) for pin in pins) for bit in each
            )
        return self._clocks[root, part]

    def _single_bits(self, sig: str, steps: Steps) -> list[Steps]:
        """The bits of a part of *sig* one by one; none when they are not known."""
        if not any(member for member, _low, _high in steps):
            sizes = self._sizes(sig)
            if sizes is None or len(steps) > len(sizes):
                return []
            steps += tuple(("", min(dim), max(dim)) for dim in sizes[len(steps) :])
        out: list[Steps] = [()]
        for member, low, high in steps:
            if len(out) * (high - low + 1) > _MAX_BITS:
                return []
            out = [(*held, (member, bit, bit)) for held in out for bit in range(low, high + 1)]
        return out if steps else []

    def _holds_bit(self, root: str, pin: Part, bit: Part) -> bool:
        """Whether *bit*, a single one, is in *pin*."""
        (net, steps), (net2, steps2) = pin, bit
        if not steps or len(steps2) < len(steps):
            return False
        if net == net2:
            return steps2[: len(steps)] == steps
        if not self._is_even(root) or any(step[0] for step in (*steps, *steps2)):
            return False
        here, there = self._offsets(net, steps), self._offsets(net2, steps2)
        return here is not None and there is not None and there[: len(here)] == here

    def _walk(self, demand: frozenset[Demand], data: bool) -> Reached | None:
        """:meth:`reached` for *demand*."""
        found: Reached = {}
        # A demand, and whether only connections lie between it and the reader.
        frontier = {(root, want, True) for root, want in demand}
        seen, depth = set(frontier), 0
        while frontier:
            before: set[tuple[str, Part, bool]] = set()
            for root, want, wired in sorted(frontier):
                if data and wired and self._is_clock(root, want):
                    continue  # like a clock on a port that is a net of its own
                if not self._is_covered(root, want):
                    return None
                for proc in self._writers(root):
                    if not self._writes(proc, root, want):
                        continue
                    held = self._index.proc_domain.get(proc)
                    if held is not None:
                        found.setdefault(held[0], {}).setdefault(proc, depth)
                    elif proc in self._index.ambiguous:
                        return None
                    elif more := self._before(proc, root, want):
                        still = wired and proc in self._index.links
                        before |= {(net, part, still) for net, part in more}
                    elif not self._is_constant(proc, root, want):
                        return None  # a value the graph does not know
            depth += 1
            frontier = before - seen
            seen |= before
        return found

    def _is_constant(self, proc: str, root: str, want: Part) -> bool:
        """Whether *proc*, which makes the bits *want* of no net, copies constants to them
        (#798): ``assign w = {a, 1'b0};`` or ``assign w[0] = 1'b0;`` to ``w[0]``."""
        if proc in self._index.links:
            return False
        if self._copied(proc, root, want) is not None:
            return True
        facts = None if proc in self._index.expressions else self._facts.proc(clocks.base_id(proc))
        if facts is None or facts.assigns is None:
            return False
        names = {self._net_name(s) for held, _c, s in self._index.drives[proc] if held == root}
        ops = {op for net, op, *of in facts.assigns if net in names and not any(of)}
        return ops == {"copy"}

    def _is_input(self, root: str) -> bool:
        """Whether an undriven net is an input of a top: all its names are inputs, one
        of a unit without instances, the others connected in each instance (else what
        drives them may stand in a connection the graph does not follow)."""
        if root not in self._inputs:
            found = [self._input_of_top(net) for net in self._names_of(root)]
            self._inputs[root] = any(found) and None not in found
        return self._inputs[root]

    def _input_of_top(self, net: str) -> bool | None:
        """Whether *net* is an input of a top module; ``None`` if it is neither that
        nor an input whose instances all connect it to a net."""
        decl = self._declared(clocks.base_id(net))
        if decl is None or decl.attrs.get("direction") not in ("input", "in"):
            return None
        path = clocks.ctx_path(net)
        if decl.scope not in self._copies:
            self._copies[decl.scope] = frozenset(self._read.design.instances(decl.scope))
        insts = {clocks.step_id(path[-1])} if path else self._copies[decl.scope]
        connected = {row.inst for row in self._formals(clocks.base_id(net))}
        return None if insts - connected else not insts

    def _is_covered(self, root: str, want: Part) -> bool:
        """Whether each bit asked for has a writer in the graph, in every instance
        (#753). One that has none, in a net that has some, may be written in a way
        the graph does not record."""
        writers = self._writers(root)
        sig, steps = want
        if not writers:
            return self._is_input(root)
        if not steps:
            return True
        if (root, want) not in self._written:
            asked: list[Steps] = [steps]
            for n, (member, low, high) in enumerate(steps):
                if not member and high > low:
                    asked = (
                        [
                            (*each[:n], ("", bit, bit), *each[n + 1 :])
                            for each in asked
                            for bit in range(low, high + 1)
                        ]
                        if high - low < _MAX_BITS
                        else []
                    )
            self._written[root, want] = bool(asked) and all(
                any(self._writes(proc, root, (sig, each), True) for proc in writers)
                for each in asked
            )
        return self._written[root, want]

    def _writers(self, root: str) -> list[str]:
        """What drives *root*, without a constant in its declaration: like an
        ``initial`` block, which the graph does not record, it clocks nothing."""
        if root not in self._drivers:
            self._drivers[root] = [
                proc
                for proc in self._index.drivers.get(root, ())
                if proc in self._index.links
                or proc in self._index.expressions
                or (facts := self._facts.proc(clocks.base_id(proc))) is None
                or not facts.initial
            ]
        return self._drivers[root]

    def meets(self, writer: str, root: str, reader: str) -> bool:
        """Whether *reader* may read a bit of the net *root* that *writer* drives."""
        key = writer, root, reader
        if key not in self._met:
            if reader in self._index.links:
                src = self._nets[reader][0]
                parts = {
                    (src, end.steps if end.actual == src else ())
                    for end in self._connections(reader)
                }
            else:
                parts = {part for _root, part in self._demands(reader, root)}
            self._met[key] = not parts or any(self._writes(writer, root, p) for p in parts)
        return self._met[key]

    def sources(self, root: str, reader: str) -> list[str]:
        """What drives a bit of *root* that *reader* may read, without a constant in
        the declaration, and without a copy between two names of the net."""
        return [
            writer
            for writer in self._writers(root)
            if {held for held, _conf, _sig in self._index.reads.get(writer, ())} != {root}
            and self.meets(writer, root, reader)
        ]

    def _writes(self, proc: str, root: str, want: Part, surely: bool = False) -> bool:
        """Whether *proc* may write a bit of *want*; *surely*: in every instance, whatever
        value the parameters in its selects have there."""
        if proc in self._index.links:
            dst = self._nets[proc][1]
            return any(
                self._overlap(root, want, (dst, end.steps if end.actual == dst else ()))
                for end in self._connections(proc)
                if end.sure or not surely
            )
        written = self._parts(proc).get("w", {})
        for held, _conf, sig in self._index.drives.get(proc, ()):
            if held != root:
                continue
            texts = written.get(self._net_name(sig))
            if texts is None:
                return True
            around = self._envs(proc, sig)
            envs = [
                env
                for text in texts
                for env in self._inside(proc, sig, around, [text])
                if self._overlap(root, want, (sig, self._steps(sig, text, env)))
            ]
            if envs and (
                not surely
                or all(
                    any(
                        env is None or all(env.get(k, v) == v for k, v in choice.items())
                        for env in envs
                    )
                    for choice in self._chosen(proc, sig)
                )
            ):
                return True
        return False

    def _envs_onto(self, proc: str, root: str, want: Part) -> list[dict[str, int] | None] | None:
        """The iterations of *proc* that may write a bit of *want*; ``None`` for all, and
        for a process in no loop: each net it reads has its own values of parameters."""
        facts = None if proc in self._index.expressions else self._facts.proc(clocks.base_id(proc))
        if facts is None or not facts.loops:
            return None
        written = self._parts(proc).get("w", {})
        out: list[dict[str, int] | None] = []
        for held, _conf, sig in self._index.drives.get(proc, ()):
            if held == root:
                texts = written.get(self._net_name(sig), ("",))
                out += [
                    env
                    for env in self._envs(proc, sig)
                    if any(
                        self._overlap(root, want, (sig, self._steps(sig, t, each)))
                        for t in texts
                        for each in self._inside(proc, sig, [env], [t])
                    )
                ]
        return out or None

    def _before(self, proc: str, root: str, want: Part) -> frozenset[Demand]:
        """What *proc*, which has no clock, makes the bits *want* of."""
        key = proc, root, want
        if key not in self._behind:
            self._behind[key] = frozenset(self._made_of(proc, root, want))
        return self._behind[key]

    def _made_of(self, proc: str, root: str, want: Part) -> set[Demand]:
        """:meth:`_before`, worked out."""
        if proc in self._index.links:
            sig, to = self._nets[proc]
            held = self._index.links[proc][0]
            return {
                (held, (sig, self._through(root, want, sig, to, end)))
                for end in self._connections(proc)
            }
        if (copied := self._copied(proc, root, want)) is not None:
            return copied
        if (copied := self._copied_fields(proc, root, want)) is not None:
            return copied
        every = self._demands(proc, None, self._envs_onto(proc, root, want))
        entries = self._parts(proc).get("a")
        if not entries:
            return every
        onto: dict[str, set[str]] = defaultdict(set)
        for held, _conf, sig in self._index.drives.get(proc, ()):
            if held == root:
                onto[self._net_name(sig)].add(sig)
        reads: dict[str, set[tuple[str, str]]] = defaultdict(set)
        for held, _conf, sig in self._index.reads.get(proc, ()):
            if not self._is_loop_variable(proc, sig):
                reads[self._net_name(sig)].add((held, sig))
        named: set[str] = set()
        out: set[Demand] = set()
        written = False
        for name, to_texts, sources in entries:
            named.update(sources)
            for sig in onto.get(name, ()):
                every_text = [*to_texts, *(t for texts in sources.values() for t in texts)]
                for env in self._inside(proc, sig, self._envs(proc, sig), every_text):
                    if not any(
                        self._overlap(root, want, (sig, self._steps(sig, text, env)))
                        for text in to_texts
                    ):
                        continue
                    written = True
                    for source, texts in sources.items():
                        out.update(
                            (held, (read, self._steps(read, text, env)))
                            for held, read in reads[source]
                            for text in texts
                        )
        if not written:
            return every
        facts = self._facts.proc(clocks.base_id(proc))
        conditions = facts.cond_reads if facts is not None else frozenset()
        return out | {
            each
            for each in every
            if (name := self._net_name(each[1][0])) in conditions or name not in named
        }
