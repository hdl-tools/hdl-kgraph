"""What the constants, variables and loop parameters of a VHDL file stand for (#664).

``v(K)`` names one bit of ``v`` if ``K`` is a constant, a variable with a known value, or
the parameter of a loop with known bounds. The declarations of an entity, architecture or
package say what its constants are (:func:`constants_of`); pass 2 looks them up, those of
other files too (:mod:`hdl_kgraph.graph.vhdl_constants`). What a process declares is known
in it alone, so :class:`ProcessValues` puts the value in its place here.

**A variable has a value only where every way to the place gives it one.** The statements
are read in order: an assignment of a constant expression counts until the next one, the
branches of an ``if`` or ``case`` are put together, a loop takes the values of what is
assigned in it, and so does the start of the process, which runs again. An argument of a
procedure, and what a subprogram of the process names, may change at any time.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from itertools import count, product
from math import prod
from typing import NamedTuple

from tree_sitter import Node as TSNode

from hdl_kgraph.graph.selects import split_select
from hdl_kgraph.names import vhdl_name

#: Values of the names in one select that are told apart; past it, it is all of the net.
MAX_VALUES = 64
#: The longest constant expression that is kept.
_MAX_TEXT = 200

_COMMENT_RE = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)
#: A name that is no field, attribute, or digit of a based literal (``16#ff#``).
_WORD_RE = re.compile(r"(?<![\w.'#\\])[a-z]\w*(?![\w#\\])")
#: The words in an integer expression that are operators.
_OPERATORS = frozenset({"mod", "rem", "abs", "and", "or", "not"})
_CALL_RE = re.compile(r"(?<![\w'])([a-z]\w*)\s*\(")
_RANGE_RE = re.compile(r"(?:[\w.]+\s+range\s+)?(.+?)\s+(to|downto)\s+(.+)", re.DOTALL)
_RANGE_OF_RE = re.compile(r"([\w.]+)\s*'\s*(?:reverse_)?range(\s*\(\s*\d+\s*\))?")

_BODIES = frozenset({"process_statement", "subprogram_definition", "sequential_block"})
_INNER = frozenset({"generate_body", "case_generate_body", "block_statement"})
#: What declares names of its own, that are none of the region it stands in.
_CLOSED = frozenset(
    {"component_declaration", "generic_clause", "port_clause", "subprogram_declaration"}
)
_VARIABLE_ASSIGNMENTS = frozenset(
    {
        "simple_variable_assignment",
        "conditional_variable_assignment",
        "selected_variable_assignment",
    }
)

#: The values a name can have, as expressions; ``None`` when they are not known.
Values = tuple[str, ...]


class Loop(NamedTuple):
    """The parameter of a loop whose bounds are no numbers."""

    left: str
    right: str
    way: str = "to"


Env = Mapping[str, "Values | Loop | None"]


def _text(node: TSNode) -> str:
    raw = (node.text or b"").decode(errors="replace")
    return vhdl_name(" ".join(_COMMENT_RE.sub(" ", raw).split()))


def _child(node: TSNode | None, *types: str) -> TSNode | None:
    return next((c for c in node.children if c.type in types), None) if node is not None else None


def _names(node: TSNode | None) -> list[str]:
    held = _child(node, "identifier_list")
    return [_text(c) for c in held.children if c.is_named] if held is not None else []


def _default(declaration: TSNode) -> str | None:
    """The value of a constant or variable, if it may be a number."""
    init = _child(declaration, "initialiser")
    text = _text(init).removeprefix(":=").strip() if init is not None else ""
    return text if 0 < len(text) <= _MAX_TEXT and '"' not in text else None


def constants_of(region: TSNode) -> dict[str, str | None]:
    """The constants that the entity, architecture or package *region* declares, each with
    its value as it is written. ``None`` for one without a known value, for one of a block
    or generate statement in it, and for each other name but those of nets that would hide
    a constant of a package."""
    out: dict[str, str | None] = {}

    def add(names: Iterable[str], value: str | None, inner: bool) -> None:
        for name in names:
            out[name] = None if inner or name in out else value

    def walk(node: TSNode, inner: bool) -> None:
        for child in node.children:
            kind = child.type
            if kind == "constant_declaration":
                add(_names(child), _default(child), inner)
            elif kind == "enumeration_literal":
                add([_text(child)], None, inner)
            elif kind.endswith("variable_declaration") or kind == "file_declaration":
                add(_names(child), None, inner)
            elif kind in ("subprogram_definition", "subprogram_declaration"):
                spec = _child(child, "function_specification", "procedure_specification")
                name = _child(spec, "identifier")
                add([_text(name)] if name is not None else [], None, inner)
            elif kind not in _BODIES and kind not in _CLOSED:
                walk(child, inner or kind in _INNER)

    walk(region, False)
    return out


def _held(text: str) -> str:
    return text if re.fullmatch(r"\w+", text) else f"({text})"


def _put(text: str, values: Mapping[str, str]) -> str:
    """*text* with *values* in the place of names."""
    return _WORD_RE.sub(lambda m: _held(values[m[0]]) if m[0] in values else m[0], text)


class ProcessValues:
    """The values of what the process *process* declares, at each name in it.

    *variables*: what it declares; *nets*: the nets of the file; *hidden*: names that a
    block around it declares."""

    def __init__(
        self, process: TSNode, variables: set[str], nets: set[str], hidden: set[str]
    ) -> None:
        self._variables, self._nets, self._hidden = variables, nets, hidden
        self._at: dict[int, Env] = {}
        body = _child(process, "sequential_block")
        if body is None or process.has_error:
            return
        head = _child(process, "process_head")
        #: What may change at any place.
        self._loose: set[str] = set()
        start: dict[str, Values | Loop | None] = dict.fromkeys(variables)
        for declaration in head.children if head is not None else ():
            if declaration.type.startswith("subprogram"):
                self._loose |= self._mentioned(declaration)
        changed = self._changed(body) | self._loose
        for declaration in head.children if head is not None else ():
            if declaration.type in ("constant_declaration", "variable_declaration"):
                value = _default(declaration)
                for name in _names(declaration):
                    known = value is not None and name not in changed
                    start[name] = self._value(value, start) if value and known else None
        self._block(body, start)

    # -- the values ----------------------------------------------------------- #
    def selects(self, ref: TSNode, select: str) -> list[str]:
        """The selects that *select* (:func:`~hdl_kgraph.graph.selects.vhdl_select`) of the
        name node *ref* stands for; ``[""]``, all of the net, when they are not known."""
        env = self._at.get(ref.id)
        words = {m[0] for m in _WORD_RE.finditer(select)}
        local = words & (self._variables | (env or {}).keys() | self._hidden)
        if not local:
            return [select]
        if env is None or any(f"{word}'" in select for word in local):
            return [""]
        given: dict[str, Values] = {}
        for word in sorted(local):
            value = env.get(word)
            if value is None:
                return [""]
            if isinstance(value, Loop):
                found = self._over(select, word, value)
                if found is None:
                    return [""]
                select = found
            else:
                given[word] = value
        return list(self._each(select, given) or [""])

    def together(
        self, selects: list[tuple[TSNode, str]], loops: dict[str, list[str]]
    ) -> list[list[str]]:
        """The selects of the name nodes of one statement for each combination of the values
        that the names in them have: ``[["[0]", "[4]"], ["[1]", "[5]"]]`` for ``m(i+4) <=
        a(i)`` in a loop. The parameter of a loop whose bounds are no numbers stays, with a
        name of its own and its bounds in *loops* (:mod:`.loop_heads`). ``""`` for a select
        that is not known."""
        given: dict[str, Values] = {}
        texts: list[str] = []
        for ref, select in selects:
            env = self._at.get(ref.id, {})
            words = {m[0] for m in _WORD_RE.finditer(select)}
            local = words & (self._variables | env.keys() | self._hidden)
            if any(env.get(word) is None or f"{word}'" in select for word in local):
                texts.append("")
                continue
            for word in sorted(local):
                value = env[word]
                if isinstance(value, Loop):
                    left, right, way = value
                    down = way == "downto"
                    bounds = [left, ">=" if down else "<=", right, "-" if down else "+", "1"]
                    name = next(
                        name
                        for n in count()
                        if loops.setdefault(name := f"{word}__for{n}", bounds) == bounds
                    )
                    select = _put(select, {word: name})
                elif value is not None:
                    given[word] = value
            texts.append(select)
        if prod(map(len, given.values())) > MAX_VALUES:
            return [[""] * len(texts)]
        return [
            [_put(text, dict(zip(given, way, strict=True))) for text in texts]
            for way in product(*given.values())
        ]

    def is_known(self, ref: TSNode, name: str) -> bool:
        """Whether the variable *name* has known values at the name node *ref*."""
        return self._at.get(ref.id, {}).get(name) is not None

    @staticmethod
    def _each(text: str, given: Mapping[str, Values]) -> Values | None:
        """*text* with each combination of the values *given*; ``None`` for too many."""
        if prod(map(len, given.values())) > MAX_VALUES:
            return None
        ways = product(*given.values())
        return tuple(dict.fromkeys(_put(text, dict(zip(given, w, strict=True))) for w in ways))

    @staticmethod
    def _over(select: str, name: str, loop: Loop) -> str | None:
        """*select* with ``[i]``, ``[i+1]`` or ``[3-i]`` for all values of ``i``, which are
        those between two; ``None`` for any other index."""
        out = ""
        for step in split_select(select) or [select]:
            times = sum(m[0] == name for m in _WORD_RE.finditer(step))
            if times:
                index = step[1:-1]
                alone = re.fullmatch(rf"{name}(?:[+-]\w+)?|\w+[+-]{name}", index)
                if times > 1 or alone is None:
                    return None
                ends = (_put(index, {name: end}) for end in loop[:2])
                step = f"[{':'.join(ends)}]"
            out += step
        return out

    def _value(self, text: str, env: Env) -> Values | None:
        """The values of the expression *text*, if it is made of numbers and constants."""
        words = {m[0] for m in _WORD_RE.finditer(text)} - _OPERATORS
        calls = {m[1] for m in _CALL_RE.finditer(text)} - _OPERATORS
        if calls or '"' in text or " when " in text or len(text) > _MAX_TEXT:
            return None
        given: dict[str, Values] = {}
        for word in sorted(words):
            if word in env:
                value = env[word]
                if not isinstance(value, tuple) or f"{word}'" in text:
                    return None
                given[word] = value
            elif word in self._hidden or word in self._variables:
                return None
            elif word in self._nets and not re.search(rf"\b{word}\s*'", text):
                return None  # the value of a signal
        return self._each(text, given)

    # -- the statements --------------------------------------------------------- #
    def _mentioned(self, node: TSNode) -> set[str]:
        return {m[0] for m in _WORD_RE.finditer(_text(node))} & self._variables

    def _targets(self, assignment: TSNode) -> set[str]:
        """The variables that *assignment* gives a value, all of them or in part."""
        operator = _child(assignment, "variable_assignment")
        if operator is None:
            return self._mentioned(assignment)
        out: set[str] = set()
        holder = _child(assignment, "select_target")
        for child in [holder] if holder is not None else assignment.children:
            if child.start_byte < operator.start_byte:
                out |= self._mentioned(child)
        return out

    def _changed(self, node: TSNode) -> set[str]:
        """The variables that some statement in *node* may change."""
        out: set[str] = set()
        for child in node.children:
            if child.type in _VARIABLE_ASSIGNMENTS:
                out |= self._targets(child)
            elif child.type in ("procedure_call_statement", "ERROR"):
                out |= self._mentioned(child)
            else:
                out |= self._changed(child)
        return out

    def _note(self, node: TSNode, env: Env) -> None:
        if node.type == "name":
            self._at[node.id] = env
        for child in node.children:
            self._note(child, env)

    def _block(self, node: TSNode, env: Env) -> Env:
        """The values after the statements in *node*, which start with *env*."""
        for child in node.children:
            if child.is_named:
                env = self._statement(child, env)
        return env

    def _statement(self, node: TSNode, env: Env) -> Env:
        kind = node.type
        if kind in _VARIABLE_ASSIGNMENTS:
            self._note(node, env)
            targets = self._targets(node)
            out = {**env, **dict.fromkeys(targets)}
            to = _child(node, "name")
            of = _child(node, "conditional_or_unaffected_expression")
            if kind == "simple_variable_assignment" and to is not None and of is not None:
                name = _text(to)
                if targets == {name} and name not in self._loose:
                    out[name] = self._value(_text(of), env)
            return out
        if kind == "if_statement_block":
            found = _child(node, "if_statement")
            return self._branch(found, env) if found is not None else env
        if kind == "case_statement":
            return self._case(node, env)
        if kind == "loop_statement":
            return self._loop(node, env)
        out = {**env, **dict.fromkeys(self._changed_by(node))}
        self._note(node, out if len(node.children) and self._changed(node) else env)
        return out

    def _changed_by(self, node: TSNode) -> set[str]:
        if node.type in ("procedure_call_statement", "ERROR"):
            return self._mentioned(node)
        return self._changed(node)

    @staticmethod
    def _joined(ways: list[Env]) -> Env:
        out = dict(ways[0])
        for name in out:
            held = [way.get(name) for way in ways]
            if any(value != held[0] for value in held):
                known = [value for value in held if isinstance(value, tuple)]
                every = tuple(dict.fromkeys(text for value in known for text in value))
                out[name] = every if len(known) == len(held) else None
        return out

    def _branch(self, node: TSNode, env: Env) -> Env:
        """The values after an ``if``, ``elsif`` or ``else`` part."""
        ways: list[Env] = []
        other = node.type == "else_statement"
        for child in node.children:
            if child.type == "if_statement_body":
                ways.append(self._block(child, env))
            elif child.type in ("elsif_statement", "else_statement"):
                other = True
                ways.append(self._branch(child, env))
            else:
                self._note(child, env)
        return self._joined(ways if other and ways else [*ways, env])

    def _case(self, node: TSNode, env: Env) -> Env:
        ways: list[Env] = []
        for child in node.children:
            if child.type != "case_body":
                self._note(child, env)
                continue
            for part in child.children:
                if part.type != "case_statement_alternative":
                    self._note(part, env)
                    continue
                after = env
                for held in part.children:
                    if held.type == "when_element":
                        self._note(held, env)
                    elif held.is_named:
                        after = self._statement(held, after)
                ways.append(after)
        return self._joined(ways) if ways else env

    def _loop(self, node: TSNode, env: Env) -> Env:
        after = {**env, **dict.fromkeys(self._changed(node))}
        inside = dict(after)
        spec = _child(_child(node, "for_loop"), "parameter_specification")
        name = _child(spec, "identifier")
        if spec is not None and name is not None:
            self._note(spec, env)
            bounds = _text(spec).partition(" in ")[2].strip()
            inside[_text(name)] = self._bounds(bounds, env)
        for child in node.children:
            if child.type == "loop_body":
                self._block(child, inside)
            elif child.type != "for_loop":
                self._note(child, inside)
        return after

    def _bounds(self, text: str, env: Env) -> Values | Loop | None:
        """What a loop parameter with the range *text* can be."""
        if of := _RANGE_OF_RE.fullmatch(text):
            if of[1] in env or of[1] in self._hidden or of[1] in self._variables:
                return None
            place = "".join((of[2] or "").split())
            return Loop(f"{of[1]}'low{place}", f"{of[1]}'high{place}")
        found = _RANGE_RE.fullmatch(text)
        ends = [self._value(end, env) for end in (found[1], found[3])] if found else []
        if not found or any(end is None or len(end) != 1 for end in ends):
            return None
        left, right = (end[0] for end in ends if end)
        if left.isdecimal() and right.isdecimal():
            low, high = (int(right), int(left)) if found[2] == "downto" else (int(left), int(right))
            if high - low < MAX_VALUES:
                return tuple(str(n) for n in range(low, high + 1)) or None
        return Loop(left, right, found[2])
