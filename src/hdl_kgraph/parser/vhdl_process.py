"""What the signals of a VHDL process are made of (#796).

:func:`read_process` gives the transfer facts of a process, as the SystemVerilog parser
records them: ``[target, op, data, index]`` for each value that a signal is given, and the
nets that its conditions read. :func:`read_assignment` does so for a concurrent assignment.
:mod:`hdl_kgraph.graph.synchronizers` judges a synchronizer by them.

**A clocked process has facts if each signal assignment in it is a register**: behind ``if
rising_edge(clk)`` or ``wait until``, or in a branch in front of the edge, which is a reset if
it only loads constants. For any other form, and for a process with a statement that is not
read here (a call of a procedure, ``force``), there are none, and a crossing into it is not
judged.

The statements are read in order. A read of a variable is one of what it was given on each way
to that place. Where it may still have the value of an earlier edge, it is a register of its
own: what is made of a counter in it is logic, but one that takes the value of a net may be a
stage of a synchronizer, which the facts can not say, so that there are none.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass, field
from typing import NamedTuple

from tree_sitter import Node as TSNode

from hdl_kgraph.graph.selects import range_bounds, split_select, vhdl_select
from hdl_kgraph.names import vhdl_name
from hdl_kgraph.parser.base import RESET_NAME_RE
from hdl_kgraph.parser.vhdl_register import (
    bare,
    clock_edges,
    decides,
    level_test,
    named_children,
    node_text,
)

_AGGREGATES = frozenset(
    {"parenthesis_expression", "element_association_list", "element_association"}
)
#: Conversions that keep each bit in its place.
_CONVERSIONS = frozenset(
    {
        *("bit_vector", "signed", "std_logic", "std_logic_vector", "std_ulogic"),
        *("std_ulogic_vector", "unsigned", "to_01", "to_bit", "to_bitvector", "to_bv"),
        *("to_slv", "to_std_logic_vector", "to_stdlogicvector", "to_stdulogic", "to_sulv"),
        *("to_stdulogicvector", "to_ux01", "to_x01", "to_x01z"),
    }
)
#: How a value only moves bits, the weakest last; the others are ``gray`` and ``logic``.
_MOVES = ("copy", "invert")
_RANGE_RE = re.compile(r"\(\s*(?P<left>.+?)\s+(?P<way>downto|to)\s+(?P<right>.+?)\s*\)$", re.DOTALL)
_SCALARS = frozenset({"std_logic", "std_ulogic", "bit", "boolean"})
_CONSTANT_INDEX_RE = re.compile(r"(?:\[\w+\])+")
#: Passes over a loop until the values of the variables no longer change.
_MAX_PASSES = 16

_IGNORED = frozenset({"null_statement", "report_statement", "assertion_statement", "comment"})
_ASSIGNMENTS = frozenset(
    {
        "simple_waveform_assignment",
        "conditional_signal_assignment",
        "selected_waveform_assignment",
    }
)

#: A value: how it is made, the names it takes, and those in an index of them.
_Value = tuple[str, frozenset[str], frozenset[str]]
#: What a variable may hold, and whether that may be the value of an earlier edge.
_State = dict[str, tuple[frozenset[_Value], bool]]


class ProcessFacts(NamedTuple):
    #: ``[target, op, data, index]``, sorted.
    assigns: list[tuple[str, str, list[str], list[str]]]
    cond_reads: list[str]


@dataclass
class Reader:
    """What the parser knows of the process and of its design unit."""

    #: The nets and variables that a node names, each with its ``name`` node.
    names: Callable[[TSNode], list[tuple[str, TSNode]]]
    #: The ``name`` nodes that a signal assignment drives, and the net each is of.
    targets: Callable[[TSNode], list[TSNode]]
    root: Callable[[TSNode], str]
    #: The text behind the name of the net in a ``name`` node.
    select: Callable[[TSNode, str], str]
    #: The values of an assignment with their conditions.
    branches: Callable[[TSNode], list[tuple[TSNode, TSNode | None]]]
    type_of: Callable[[str], str]
    variables: Collection[str]
    nets: Collection[str]
    #: The one clock of the process; empty for a combinational one.
    clock: str = ""


class _NotRead(Exception):
    """The process has a form that no facts are recorded of."""


def read_process(process: TSNode, body: TSNode, reader: Reader) -> ProcessFacts | None:
    """The facts of the process *process* with the statements *body*."""
    head = next((c for c in process.children if c.type == "process_head"), None)
    inner = head.children if head is not None else ()
    if process.has_error or any(c.type.startswith("subprogram") for c in inner):
        return None
    if not set(reader.variables).isdisjoint(reader.nets):
        return None
    walk = _Walk(reader)
    fixed: _Value = "copy", frozenset(), frozenset()
    constants: _State = {}
    for declaration in inner:
        if declaration.type == "constant_declaration":
            names = next(c for c in declaration.children if c.type == "identifier_list")
            for name in named_children(names):
                constants[vhdl_name(node_text(name))] = frozenset({fixed}), False
    try:
        walk.block(body, constants, "" if reader.clock else "comb")
        return walk.facts() if walk.clocked or not reader.clock else None
    except _NotRead:
        return None


def read_assignment(node: TSNode, reader: Reader) -> ProcessFacts | None:
    """The facts of the concurrent assignment *node*, which waits for no clock."""
    walk = _Walk(reader)
    try:
        walk.signal(node, {}, "comb")
        return walk.facts()
    except _NotRead:
        return None


def read_expression(node: TSNode, reader: Reader) -> tuple[str, list[str], list[str]]:
    """How the actual *node* of a port map is made, the names it takes, and those in an index
    (#803)."""
    op, data, index = _Walk(reader)._value(node)
    return op, sorted(data), sorted(index - data)


def constant_elements(
    parts: dict[str, list[str]], nets: Collection[str], hidden: Collection[str]
) -> dict[str, list[str]]:
    """The one constant-looking element that *parts*, the selects that a process reads of
    each net, name of it: ``{"v": ["1"]}`` for ``{"v": ["[1]"]}`` (#548)."""
    out: dict[str, list[str]] = {}
    for name, texts in parts.items():
        if len(texts) == 1 and _CONSTANT_INDEX_RE.fullmatch(texts[0]):
            found = texts[0][1:-1].split("][")
            if name in nets and name not in hidden and not set(found) & set(hidden):
                out[name] = found
    return out


@dataclass
class _Walk:
    reader: Reader
    #: The clock edge was found.
    clocked: bool = False
    facts_: set[tuple[str, _Value]] = field(default_factory=set)
    conds: set[str] = field(default_factory=set)
    #: All that each variable is given anywhere.
    given: dict[str, set[_Value]] = field(default_factory=dict)
    loops: list[str] = field(default_factory=list)

    # -- the statements -------------------------------------------------------- #
    def block(self, node: TSNode, state: _State, region: str) -> _State:
        """The variables after the statements in *node*. *region*: ``clock`` behind the
        edge, ``async`` in a branch in front of it, ``comb`` if there is none, else empty."""
        statements = [c for c in node.children if c.is_named and c.type != "comment"]
        waits = [n for n, child in enumerate(statements) if child.type == "wait_statement"]
        if waits:  # one for all of the process, at its start or its end
            if len(waits) > 1 or waits[0] not in (0, len(statements) - 1):
                raise _NotRead
            if region or node.type != "sequential_block":
                raise _NotRead
            self._wait(statements.pop(waits[0]))
            region = "clock"
        for child in statements:
            state = self._statement(child, state, region)
        return state

    def _statement(self, node: TSNode, state: _State, region: str) -> _State:
        kind = node.type
        if kind in _IGNORED:
            return state
        if kind in _ASSIGNMENTS:
            self.signal(node, state, region)
            return state
        if kind.endswith("variable_assignment"):
            return self._variable(node, state)
        if kind == "if_statement_block":
            return self._if(node, state, region)
        if kind == "case_statement":
            return self._case(node, state, region)
        if kind == "loop_statement":
            return self._loop(node, state, region)
        if kind in ("exit_statement", "next_statement") and self.loops:
            self._condition(node, state)
            return state
        raise _NotRead

    def _wait(self, node: TSNode) -> None:
        parts = named_children(node)
        if len(parts) != 1 or parts[0].type != "condition_clause":
            raise _NotRead
        cond = next(c for c in reversed(named_children(parts[0])) if c.type != "until")
        if {name for name, _ref in self.reader.names(cond)} == {self.reader.clock}:
            self.clocked = True  # ``wait until clk = '1'``, too
        else:
            self._edge(cond, {})

    def _edge(self, cond: TSNode, state: _State) -> None:
        """Take *cond* as the test for the clock edge; the rest of it is a condition."""
        edges = clock_edges(cond, self.reader.nets)
        if {edge.clock for edge in edges} != {self.reader.clock} or not decides(cond, edges):
            raise _NotRead
        self.clocked = True
        self._condition(cond, state, [site for edge in edges for site in edge.sites])

    def _condition(self, node: TSNode, state: _State, without: Collection[TSNode] = ()) -> None:
        spans = [(site.start_byte, site.end_byte) for site in without]
        for name, ref in self.reader.names(node):
            if not any(lo <= ref.start_byte < hi for lo, hi in spans):
                _op, data, index = self._now("copy", {name}, set(), state)
                self.conds |= data | index

    @staticmethod
    def _arms(node: TSNode) -> Iterator[tuple[TSNode | None, TSNode]]:
        """``(condition, statements)`` of each branch of an ``if``."""
        cond: TSNode | None = None
        for child in node.children:
            if child.type == "if_statement_body":
                yield cond, child
            elif child.type in ("if_statement", "elsif_statement", "else_statement"):
                yield from _Walk._arms(child)
            elif child.is_named and child.type not in ("if", "elsif", "else", "comment", "end_if"):
                cond = child

    def _if(self, node: TSNode, state: _State, region: str) -> _State:
        arms = list(self._arms(node))
        ways: list[_State] = []
        total = bool(arms) and arms[-1][0] is None
        for n, (cond, body) in enumerate(arms):
            inside = region
            if not region and cond is not None and clock_edges(cond, self.reader.nets):
                if n + 1 != len(arms):
                    raise _NotRead
                self._edge(cond, state)
                inside = "clock"
            elif not region and any(self._has_edge(*arm) for arm in arms[n + 1 :]):
                inside = "async"
                if cond is None or level_test(cond) is None:
                    raise _NotRead
            elif not region and cond is not None and self._has_edge(None, body):
                raise _NotRead  # a gate in front of the edge
            elif cond is not None:
                if clock_edges(cond, self.reader.nets):
                    raise _NotRead
                self._condition(cond, state)
            ways.append(self.block(body, dict(state), inside))
        return self._joined(ways if total else [*ways, state])

    def _has_edge(self, cond: TSNode | None, body: TSNode) -> bool:
        if cond is not None and clock_edges(cond, self.reader.nets):
            return True
        return any(
            self._has_edge(*arm)
            for child in body.children
            if child.type == "if_statement_block"
            for arm in self._arms(child)
        )

    def _case(self, node: TSNode, state: _State, region: str) -> _State:
        ways: list[_State] = []
        for child in node.children:
            if child.type != "case_body":
                self._condition(child, state)
                continue
            for part in child.children:
                if part.type == "case_statement_alternative":
                    after = dict(state)
                    for held in part.children:
                        if held.is_named and held.type != "when_element":
                            after = self._statement(held, after, region)
                    ways.append(after)
        return self._joined(ways or [state])

    def _loop(self, node: TSNode, state: _State, region: str) -> _State:
        parameter = ""
        body: TSNode | None = None
        for child in node.children:
            if child.type == "loop_body":
                body = child
                continue
            if child.type == "for_loop":
                spec = next(c for c in child.children if c.type == "parameter_specification")
                parameter = vhdl_name(node_text(named_children(spec)[0])).strip()
            self._condition(child, state)
        if body is None or parameter in self.reader.variables or parameter in self.reader.nets:
            raise _NotRead
        self.loops.append(parameter)
        before = {name: set(held) for name, held in self.given.items()}
        for _ in range(_MAX_PASSES):
            after = self._joined([state, self.block(body, dict(state), region)])
            # ``exit`` may leave it with any value that was given in it.
            for name, held in self.given.items():
                if new := frozenset(held - before.get(name, set())):
                    values, old = after.get(name, (frozenset(), True))
                    after[name] = (values | new, old)
            if after == state:
                self.loops.pop()
                return state
            state = after
        raise _NotRead

    @staticmethod
    def _joined(ways: list[_State]) -> _State:
        out: _State = {}
        for name in {name for way in ways for name in way}:
            held = [way.get(name, (frozenset[_Value](), True)) for way in ways]
            out[name] = frozenset().union(*(v for v, _old in held)), any(old for _v, old in held)
        return out

    # -- the assignments ------------------------------------------------------- #
    def signal(self, node: TSNode, state: _State, region: str) -> None:
        targets = [(self.reader.root(t), t) for t in self.reader.targets(node)]
        if not region or not targets or any(not root for root, _t in targets):
            raise _NotRead
        picks = {
            name for root, t in targets for name, ref in self.reader.names(t) if ref.id != t.id
        }
        selected = next((c for c in node.children if c.type == "selected_waveforms"), None)
        if selected is not None:
            self._condition(next(c for c in node.children if c.type == "with_expression"), state)
            values = [c for c in selected.children if c.type == "waveform"]
        else:
            values = []
            for value, cond in self.reader.branches(node):
                values.append(value)
                if cond is not None:
                    self._condition(cond, state)
        if not values:
            raise _NotRead
        for value in values:
            if node_text(value).strip().lower() == "unaffected":
                continue
            op, data, index = self._value(value)
            for root, target in targets:
                kind, taken = op, set(data)
                if root in taken and op == "copy":  # ``not`` makes it a toggle
                    if len(targets) > 1:
                        kind = "logic"
                    else:
                        moved = self._own_bits(root, target, value)
                        if moved is None:
                            kind = "logic"
                        elif not moved:  # it holds these bits, which is no further stage
                            taken.discard(root)
                            if not taken:
                                continue
                fact = self._now(kind, taken, index | picks, state)
                if fact[0] == "copy" and root in fact[1] and root not in taken:
                    # Its own value, through a variable: one bit has one place.
                    if self.reader.type_of(root).strip().lower() not in _SCALARS:
                        raise _NotRead
                    if not (rest := fact[1] - {root}):
                        continue
                    fact = fact[0], rest, fact[2]
                if region == "async" and (fact[1] or fact[2]):
                    fact = "logic", fact[1] | fact[2], frozenset()
                self.facts_.add((root, fact))

    def _variable(self, node: TSNode, state: _State) -> _State:
        operator = next((c for c in node.children if c.type == "variable_assignment"), None)
        if operator is None or node.type != "simple_variable_assignment":
            raise _NotRead
        to = [c for c in named_children(node) if c.end_byte <= operator.start_byte]
        target = to[-1] if to else None
        value = named_children(node)[-1]
        if target is None or target.type != "name" or value.start_byte < operator.end_byte:
            raise _NotRead
        name = vhdl_name(node_text(named_children(target)[0]))
        if name not in self.reader.variables:
            raise _NotRead  # a shared one
        picks = {n for n, ref in self.reader.names(target) if ref.id != target.id}
        values: list[tuple[str, set[str], set[str]]] = []
        for child in [value] if len(named_children(value)) < 2 else [value, *value.children]:
            if child.type == "when_expression":
                self._condition(child, state)
        if any(c.type == "when_expression" for c in value.children):
            values.append(("logic", {n for n, _ref in self.reader.names(value)}, set()))
        else:
            values.append(self._value(value))
        new = frozenset(self._now(op, data, index | picks, state) for op, data, index in values)
        self.given.setdefault(name, set()).update(new)
        if len(named_children(target)) == 1:
            return {**state, name: (new, False)}
        held, old = state.get(name, (frozenset(), True))
        return {**state, name: (held | new, old)}

    # -- the values ------------------------------------------------------------- #
    def _now(self, op: str, data: Collection[str], index: Collection[str], state: _State) -> _Value:
        """The value with what the variables in it hold at a place with *state*. A variable
        that may hold the value of an earlier edge keeps its name (:meth:`facts`)."""
        out: set[str] = set()
        picks: set[str] = set()
        for name in data:
            if name in self.loops:
                continue
            if name not in self.reader.variables:
                out.add(name)
                continue
            held, old = state.get(name, (frozenset(), True))
            if old:
                out.add(name)
            for by, taken, chosen in held:
                out |= taken
                picks |= chosen
                if op in _MOVES:
                    if by in _MOVES:
                        op = max(op, by, key=_MOVES.index)
                    else:
                        alone = op == "copy" and by == "gray" and len(data) == len(held) == 1
                        op = "gray" if alone else "logic"
        for name in index:
            if name in self.loops:
                continue
            if name not in self.reader.variables:
                picks.add(name)
                continue
            held, old = state.get(name, (frozenset(), True))
            if old or len(held) != 1:
                op = "logic"  # not the same bit at each edge
                picks.add(name)
            for _by, taken, chosen in held:
                picks |= taken | chosen
        return op, frozenset(out), frozenset(picks)

    def _value(self, node: TSNode) -> tuple[str, set[str], set[str]]:
        """How the expression *node* is made, of which names, and those in an index."""
        names = {ref.id: name for name, ref in self.reader.names(node)}
        data: set[str] = set()
        index: set[str] = set()
        op = self._kind(node, names, data, index)
        if op == "logic":
            return op, set(names.values()), set()
        return op, data, index

    def _kind(self, node: TSNode, names: dict[int, str], data: set[str], index: set[str]) -> str:
        if node.type == "waveform":
            parts = named_children(node)
            return self._kind(parts[0], names, data, index) if len(parts) == 1 else "logic"
        if node.type == "waveform_element":  # the rest of it is ``after 1 ns``
            return self._kind(named_children(node)[0], names, data, index)
        if node.type == "conditional_or_unaffected_expression":
            parts = named_children(node)
            return self._kind(parts[0], names, data, index) if len(parts) == 1 else "logic"
        node = bare(node)
        if not any(self._inside(ref, node) for ref in self._refs(node, names)):
            return "copy"  # a constant
        parts = named_children(node)
        if node.type == "name":
            if (inner := self._converted(node)) is not None:
                return self._kind(inner, names, data, index)
            if node.id not in names or any(c.type == "attribute" for c in parts):
                return "logic"
            data.add(names[node.id])
            index |= {names[ref.id] for ref in self._refs(node, names) if ref.id != node.id}
            return "copy"
        if node.type == "simple_expression" and len(parts) == 2:
            if node_text(parts[0]).strip().lower() != "not":
                return "logic"
            return self._worst(["invert", self._kind(parts[1], names, data, index)])
        if node.type == "simple_expression" and len(parts) == 3 and node_text(parts[1]) == "&":
            return self._worst([self._kind(part, names, data, index) for part in parts[::2]])
        if node.type in _AGGREGATES:
            return self._aggregate(node, names, data, index)
        if (source := self._gray(node)) is not None and source in names.values():
            data.add(source)
            return "gray"
        return "logic"

    @staticmethod
    def _worst(kinds: list[str]) -> str:
        return max(kinds, key=_MOVES.index) if set(kinds) <= set(_MOVES) else "logic"

    @staticmethod
    def _inside(node: TSNode, region: TSNode) -> bool:
        return region.start_byte <= node.start_byte and node.end_byte <= region.end_byte

    @staticmethod
    def _refs(node: TSNode, names: dict[int, str]) -> list[TSNode]:
        out: list[TSNode] = []
        todo = [node]
        while todo:
            at = todo.pop()
            if at.id in names:
                out.append(at)
            todo += at.children
        return out

    def _aggregate(
        self, node: TSNode, names: dict[int, str], data: set[str], index: set[str]
    ) -> str:
        while node.type == "parenthesis_expression" and len(named_children(node)) == 1:
            node = named_children(node)[0]
        elements = [node] if node.type == "element_association" else named_children(node)
        kinds: list[str] = []
        for element in elements:
            if element.type != "element_association":
                return "logic"
            parts = [c for c in element.children if c.type != "comment"]
            arrow = next((n for n, c in enumerate(parts) if node_text(c).strip() == "=>"), None)
            choices = parts[: arrow or 0]
            if any(self._refs(choice, names) for choice in choices):
                return "logic"
            kinds.append(self._kind(parts[-1], names, data, index))
        return self._worst(kinds) if kinds else "logic"

    def _converted(self, node: TSNode) -> TSNode | None:
        """The argument of the conversion, or of the type (``unsigned'(a & b)``), that the
        ``name`` node *node* is."""
        parts = named_children(node)
        if parts and parts[-1].type == "attribute":
            typed = named_children(parts[-1])
            return typed[0] if [c.type for c in typed] == ["parenthesis_expression"] else None
        if len(parts) < 2 or parts[-1].type != "parenthesis_group":
            return None
        if any(part.type == "parenthesis_group" for part in parts[:-1]):
            return None
        word = vhdl_name(node_text(parts[-2])).lstrip(". ").strip()
        if word not in _CONVERSIONS or word in self.reader.nets or word in self.reader.variables:
            return None
        return self._argument(parts[-1])

    @staticmethod
    def _argument(group: TSNode, count: int = 1, at: int = 0) -> TSNode | None:
        lists = named_children(group)
        found = named_children(lists[0]) if len(lists) == 1 else []
        if len(found) != count:
            return None
        inner = found[at]
        while inner.type in ("association_element", "conditional_expression"):
            parts = named_children(inner)
            if len(parts) != 1:
                return None
            inner = parts[0]
        return inner

    # -- a gray code ------------------------------------------------------------- #
    def _gray(self, node: TSNode) -> str | None:
        """``b`` of ``b xor shift_right(b, 1)``, ``b xor (b srl 1)`` and ``b xor ('0' &
        b(7 downto 1))``."""
        parts = named_children(node)
        if node.type != "logical_expression" or len(parts) != 3:
            return None
        if node_text(parts[1]).strip().lower() != "xor":
            return None
        for plain, shifted in ((parts[0], parts[2]), (parts[2], parts[0])):
            name = self._whole(plain)
            if name and self._shifted(shifted) == name:
                return name
        return None

    def _plain(self, node: TSNode) -> TSNode:
        """*node* without parentheses and conversions."""
        while True:
            node = bare(node)
            inner = self._converted(node) if node.type == "name" else None
            if inner is None:
                return node
            node = inner

    def _whole(self, node: TSNode) -> str:
        node = self._plain(node)
        return vhdl_name(node_text(node)) if re.fullmatch(r"\w+", node_text(node)) else ""

    def _shifted(self, node: TSNode) -> str:
        node = self._plain(node)
        parts = named_children(node)
        if node.type == "shift_expression" and len(parts) == 3:
            by_one = node_text(parts[2]).strip() == "1"
            down = node_text(parts[1]).strip().lower() == "srl"
            return self._whole(parts[0]) if by_one and down else ""
        if node.type == "name" and len(parts) == 2 and parts[1].type == "parenthesis_group":
            if vhdl_name(node_text(parts[0])).strip() == "shift_right":
                value, count = (self._argument(parts[1], 2, at) for at in (0, 1))
                if value is not None and count is not None and node_text(count).strip() == "1":
                    return self._whole(value)
            return ""
        if node.type == "simple_expression" and len(parts) == 3 and node_text(parts[1]) == "&":
            rest = self._plain(parts[2])
            found = re.fullmatch(
                r"(\w+)\s*\([^()]+?\s+downto\s+1\s*\)", node_text(rest), re.IGNORECASE
            )
            if found is not None and re.fullmatch(r"'0'|\"0\"", node_text(bare(parts[0])).strip()):
                return vhdl_name(found[1])
        return ""

    # -- a register that loads its own bits (#621) --------------------------------- #
    def _own_bits(self, root: str, target: TSNode, value: TSNode) -> bool | None:
        """Whether the bits of the net *root* that *value* gives to its part *target* are
        others, as in a shift register: ``s <= s(0) & d;``. ``None`` if that is not certain."""
        pieces = self._pieces(value)
        own = [
            (n, vhdl_select(self.reader.select(piece, root)))
            for n, piece in enumerate(pieces or ())
            if piece.type == "name" and self.reader.root(piece) == root
        ]
        if pieces is None or not own:
            return None
        to = vhdl_select(self.reader.select(target, root))
        found: set[bool | None] = set()
        for n, select in own:
            if len(pieces) == 1:
                found.add(self._apart(to, select))
            else:
                found.add(self._is_moved(root, to, select, n, len(pieces)))
        if None in found:
            return None
        return True in found

    def _pieces(self, node: TSNode) -> list[TSNode] | None:
        """What *node* puts side by side, the leftmost first."""
        while node.type in ("waveform", "waveform_element"):
            node = named_children(node)[0]
        node = self._plain(node)
        parts = named_children(node)
        if node.type == "simple_expression" and len(parts) == 3 and node_text(parts[1]) == "&":
            left, right = self._pieces(parts[0]), self._pieces(parts[2])
            return None if left is None or right is None else [*left, *right]
        return [node] if node.type == "name" or node.type.endswith("literal") else None

    def _apart(self, to: str, select: str) -> bool | None:
        """Whether two selects of one net, for as many bits, are not the same ones."""
        if to == select:
            return False
        one, other = split_select(to), split_select(select)
        if not one or not other or len(one) != len(other):
            return None
        for left, right in zip(one, other, strict=True):
            if left == right:
                continue
            if left[0] == "." and right[0] == ".":
                return True
            if left[0] == "." or right[0] == ".":
                return None
            ends = [range_bounds(step) for step in (left, right)]
            if ends[0][1] != ends[1][1]:
                return None
            for a, b in ((ends[0][0], ends[1][0]), (ends[0][2], ends[1][2])):
                if a.isdecimal() and b.isdecimal() and int(a) != int(b):
                    return True
            offsets = [
                re.fullmatch(rf"({'|'.join(filter(None, self.loops)) or '$^'})([+-]\d+)?", end[0])
                for end in ends
            ]
            if offsets[0] and offsets[1] and offsets[0][1] == offsets[1][1]:
                return int(offsets[0][2] or 0) != int(offsets[1][2] or 0)
            return None
        return None

    def _is_moved(self, root: str, to: str, select: str, place: int, count: int) -> bool | None:
        """Whether the bits *select* at the place *place* of *count* pieces side by side get
        another place in the part *to* of *root*. The end of the range at which the index
        is known tells it: ``s(N-2 downto 0) & d`` moves up, for any ``N``."""
        step = to or self._range(root)
        steps = split_select(select) or []
        if (
            step is None
            or len(steps) != 1
            or steps[0][0] != "["
            or len(split_select(step) or ()) != 1
        ):
            return None
        first, _op, last = range_bounds(step)
        left, op, right = range_bounds(steps[0])
        right = right if op else left
        for end, own, outer in ((left, first, place == 0), (right, last, place == count - 1)):
            if end.isdecimal() and own.isdecimal():
                if end == own and not outer:
                    return True
                if end != own and outer:
                    return True
                if end == own:
                    return False
        return None

    def _range(self, root: str) -> str | None:
        found = _RANGE_RE.search(self.reader.type_of(root).strip())
        return None if found is None else vhdl_select(f"({found['left']} downto {found['right']})")

    # -- the result ----------------------------------------------------------------- #
    def facts(self) -> ProcessFacts:
        """All that is recorded, with what a variable is made of for one that may hold the
        value of an earlier edge."""

        def made(names: Collection[str]) -> set[str]:
            seen, todo = set(names), list(names)
            while todo:
                for _op, data, index in self.given.get(todo.pop(), ()):
                    new = (data | index) - seen
                    seen |= new
                    todo += sorted(new)
            return seen - set(self.reader.variables)

        def moved(names: Collection[str]) -> bool:
            """Whether one of the registers *names* takes the value of a net."""
            seen, todo = set(names) & variables, list(set(names) & variables)
            while todo:
                for op, data, _index in self.given.get(todo.pop(), ()):
                    if op != "logic" and data - variables:
                        return True
                    todo += (new := (data & variables) - seen)
                    seen |= new
            return False

        variables = set(self.reader.variables)
        if moved(self.conds):
            raise _NotRead
        assigns: set[tuple[str, str, tuple[str, ...], tuple[str, ...]]] = set()
        for target, (op, data, index) in self.facts_:
            if moved(data | index):
                raise _NotRead
            if not variables.isdisjoint(data):
                op = "logic"
            assigns.add((target, op, tuple(sorted(made(data))), tuple(sorted(made(index)))))
        conds = made(self.conds)
        if self.reader.clock:
            conds = {name for name in conds if not RESET_NAME_RE.search(name)}
        return ProcessFacts(
            [(t, op, list(d), list(i)) for t, op, d, i in sorted(assigns)], sorted(conds)
        )
