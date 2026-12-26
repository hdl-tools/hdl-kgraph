"""Object aliases of VHDL (#691): ``alias x : std_logic is v(1);``.

``x`` is a second name of ``v(1)``, not a net. So that every fact of the file is that of
the same design without the alias, :func:`without_aliases` writes the source with each use
of ``x`` replaced by ``v(1)``, on the same lines, and the walker reads that.

* The rules of visibility decide what a name means: the innermost declaration before it,
  with the entity of an architecture and the packages in a ``use`` clause, if this file
  holds them. :attr:`AliasReader.shared` is for the other files: the aliases of an entity
  and of a package, which pass 2 looks up.
* An alias may number its elements anew: with ``alias x : std_logic_vector(1 to 4) is v(6
  downto 3)``, ``x(2)`` is ``v(5)`` and ``x(i)`` is ``v(7-i)``. Where another file
  declares ``v``, ``x(i)`` is read as ``v(i)``, and pass 2 warns if the ranges differ
  (:attr:`AliasReader.assumed`). With a type that this file does not say the range of,
  ``x(i)`` is read as all of what ``x`` names.
* An alias of a type or a subprogram stays as it is. An external name of a signal is an
  extended identifier here (:func:`~hdl_kgraph.names.read_external_names`, #571), and
  starts where the alias is declared, not where it is used.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from tree_sitter import Node as TSNode

from hdl_kgraph.graph.selects import closing, split_select, vhdl_select
from hdl_kgraph.names import (
    EXTENDED_ID,
    external_name,
    external_path,
    vhdl_identifiers,
    vhdl_name,
)

_ALIAS_RE = re.compile(rb"\balias\b", re.IGNORECASE)
_COMMENT_RE = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)
#: The name at the start of an expanded alias: ``v`` of ``v(1)``.
_HEAD_RE = re.compile(rf"\s*({EXTENDED_ID}|[A-Za-z]\w*)")

#: A name in an expression that is no part of another, with the blanks before a ``(``.
_NAME_RE = re.compile(rf"(?<![\w.'\"\\])({EXTENDED_ID}|[A-Za-z]\w*)(?![\"\w])(?:\s*(?=\())?")
#: The same in the text of ``part_copies``, with its select.
_PART_RE = re.compile(rf"(?<![\w.'$])({EXTENDED_ID}|[A-Za-z]\w*)((?:\[[^][]*\])*)")

#: What opens a declarative region. The names of an ``if`` or ``case`` generate arm and of
#: a loop are visible in it alone.
_REGIONS = frozenset(
    {
        "block_statement",
        "case_generate_body",
        "for_generate_statement",
        "generate_body",
        "loop_statement",
        "process_statement",
        "subprogram_declaration",
        "subprogram_definition",
    }
)
#: The statements that a path has a step for.
_LABELLED = frozenset(
    {
        "block_statement",
        "case_generate_statement",
        "for_generate_statement",
        "if_generate_statement",
    }
)
#: The units, which another one can extend.
_UNITS = frozenset(
    {"architecture_definition", "entity_declaration", "package_declaration", "package_definition"}
)
#: Declarations with an ``identifier_list``, and whether they are of a net.
_OBJECTS = {
    "constant_declaration": False,
    "file_declaration": False,
    "interface_constant_declaration": False,
    "interface_declaration": True,
    "interface_file_declaration": False,
    "interface_signal_declaration": True,
    "interface_variable_declaration": False,
    "signal_declaration": True,
    "variable_declaration": False,
}
#: What holds no use of an object that the walker reads.
_SKIPPED = frozenset(
    {
        "attribute_specification",
        "component_declaration",
        "configuration_declaration",
        "configuration_specification",
        "context_declaration",
        "type_declaration",
    }
)
_OPPOSITE = {"to": "downto", "downto": "to"}


class Range(NamedTuple):
    left: str
    dir: str
    right: str


#: The range of a type that this file does not say.
_UNKNOWN = Range("?", "to", "?")
#: Types that have no elements.
_BIT_TYPES = frozenset({"", "std_logic", "std_ulogic", "bit", "boolean", "integer", "x01", "x01z"})


@dataclass(eq=False)
class _Object:
    """A declared name that is no alias of an object."""

    kind: str  # "net", "object" (a variable, constant, loop parameter) or "other"
    type: str = ""
    range: Range | None = None


@dataclass(eq=False)
class _Alias:
    #: What it names, with no alias in it, and what one of its elements is a part of
    #: (``v`` for ``v(6 downto 3)``).
    text: str
    part_of: str
    #: Its own numbering and that of *part_of*, if they differ; the second may be unknown.
    range: Range | None
    target_range: Range | None
    #: Its numbering, the same or not, if it is known.
    seen: Range | None
    #: ``(object, range)``: what is taken to be the range of one of another file.
    assumed: tuple[str, Range] | None
    #: What the names in *text* mean where it is declared.
    means: dict[str, _Object | None]
    #: The package whose declaration it is.
    package: str | None = None


_Declared = _Object | _Alias


@dataclass(eq=False)
class _Region:
    outer: _Region | None = None
    names: dict[str, _Declared] = field(default_factory=dict)
    #: ``(package region, symbol)`` of its ``use`` clauses.
    uses: list[tuple[_Region, str]] = field(default_factory=list)
    package: str | None = None

    def find(self, name: str) -> _Declared | None:
        """What *name* means here; ``None`` if this file does not say."""
        region: _Region | None = self
        while region is not None:
            if (found := region.names.get(name)) is not None:
                return found
            region = region.outer
        region = self
        while region is not None:
            for package, symbol in region.uses:
                if symbol in ("all", name) and (found := package.names.get(name)) is not None:
                    return found
            region = region.outer
        return None


def _bare(text: str) -> str:
    """*text* without a bracket around all of it."""
    while text.startswith("(") and _last_group(text) == 0:
        text = text[1:-1].strip()
    return text


def _held(text: str) -> str:
    """*text* as an operand."""
    return text if re.fullmatch(r"\w+", text) else f"({text})"


def _map_index(index: str, own: Range, target: Range) -> str:
    """The index in *target* of the element that is *index* in *own*: both ranges
    start with the same element."""
    index, first, base = _bare(index), _bare(own.left), _bare(target.left)
    if not (first.isdecimal() and base.isdecimal()):
        ahead = (index, first) if own.dir == "to" else (first, index)
        sign = "+" if target.dir == "to" else "-"
        return f"{_held(base)}{sign}({_held(ahead[0])}-{_held(ahead[1])})"
    if own.dir != target.dir:
        total = int(base) + int(first)
        return str(total - int(index)) if index.isdecimal() else f"{total}-{_held(index)}"
    offset = int(base) - int(first)
    if index.isdecimal():
        return str(int(index) + offset)
    return _held(index) + (f"{offset:+d}" if offset else "")


def _map_step(index: str, own: Range, target: Range) -> str | None:
    """:func:`_map_index` of an index or of a slice, ``None`` if it is neither."""
    part = _split_range(index)
    if part is not None:
        left, right = (_map_index(i, own, target) for i in (part.left, part.right))
        way = target.dir if part.dir == own.dir else _OPPOSITE[target.dir]
        return f"{left} {way} {right}"
    return None if not index or "'" in index else _map_index(index, own, target)


def element(alias: Mapping[str, Any], index: str) -> str:
    """The text for ``x(index)`` where ``x`` is an *alias* of :attr:`AliasReader.shared`:
    all of what it names if the element is not known."""
    if "own" not in alias:
        return f"{alias['part_of']}({index})"
    if "target" not in alias:
        return str(alias["text"])
    mapped = _map_step(index, Range(*alias["own"]), Range(*alias["target"]))
    return str(alias["text"]) if mapped is None else f"{alias['part_of']}({mapped})"


def alias_net(alias: Mapping[str, Any]) -> str:
    """The net that *alias* is, or is a part of: ``v`` for ``v(1)``."""
    head = _HEAD_RE.match(str(alias["text"]))
    return vhdl_name(head[1]) if head else ""


def unaliased(text: str, find: Callable[[str], Mapping[str, Any] | None]) -> str:
    """The VHDL expression *text* with each name that *find* knows as an alias replaced
    by what it names."""
    out, at = "", 0
    for word in _NAME_RE.finditer(text):
        if word.start() < at or (alias := find(vhdl_name(word[1]))) is None:
            continue
        out += text[at : word.start()]
        at = word.end()
        end = closing(text, at) if text[at : at + 1] == "(" else -1
        if end > 0:
            out += element(alias, unaliased(text[at + 1 : end - 1], find))
            at = end
        else:
            out += alias["text"]
    return out + text[at:]


def chained(alias: Mapping[str, Any], inner: Mapping[str, Any]) -> dict[str, Any]:
    """*alias*, whose object is itself an alias, *inner*."""

    def plain(text: str) -> str:
        first = True

        def find(_name: str) -> Mapping[str, Any] | None:
            nonlocal first
            held, first = inner if first else None, False
            return held

        return unaliased(text, find)

    out = {**alias, "text": plain(alias["text"])}
    if alias["part_of"] != alias_net(alias):
        return {**out, "part_of": plain(alias["part_of"])}
    out["part_of"] = inner["part_of"]
    if "own" not in inner:
        return out
    if "own" not in alias:
        return {**out, **{k: inner[k] for k in ("own", "target") if k in inner}}
    target = alias.get("target")
    inner_target = inner.get("target")
    if target is None or inner_target is None:
        out.pop("target", None)
        return out
    step = _map_step(" ".join(target), Range(*inner["own"]), Range(*inner_target))
    return {**out, "target": list(_split_range(step or "") or target)}


def unaliased_facts(
    attrs: dict[str, Any], find: Callable[[str], Mapping[str, Any] | None]
) -> dict[str, Any]:
    """The attrs of a PROCESS with the nets that *find* knows as aliases named as such."""

    def net(name: str) -> str:
        alias = find(name)
        return name if alias is None else alias_net(alias)

    def parts(name: str, steps: str) -> tuple[str, str]:
        """Of ``x`` and its select ``[1]``: the net and the select."""
        alias = find(name)
        if alias is None:
            return name, steps
        held = split_select(steps) or []
        text = element(alias, held[0][1:-1]) if held else str(alias["text"])
        name = alias_net(alias)
        return name, vhdl_select(text[len(name) :]) + "".join(held[1:])

    def copied(text: str) -> str:
        return _PART_RE.sub(lambda m: "".join(parts(m[1], m[2])), text)

    out = dict(attrs)
    if "sensitivity" in out:
        out["sensitivity"] = [net(name) for name in out["sensitivity"]]
    if "assigns" in out:
        out["assigns"] = [
            [net(target), op, *([net(n) for n in names] for names in rest)]
            for target, op, *rest in out["assigns"]
        ]
        out["cond_reads"] = [net(name) for name in out.get("cond_reads") or ()]
    if "part_copies" in out:
        out["part_copies"] = [[copied(text) for text in pair] for pair in out["part_copies"]]
    if "copies" in out:
        out["copies"] = [[copied(text) for text in pair] for pair in out["copies"]]
    if entries := (out.get("parts") or {}).get("a"):
        out["parts"] = {**out["parts"], "a": [_of_net(entry, net) for entry in entries]}
    clocks: dict[str, set[str]] = {}
    for name, selects in ((out.get("parts") or {}).get("c") or {}).items():
        for select in selects:
            held, part = parts(name, select)
            clocks.setdefault(held, set()).add(part)
    if clocks:
        found = {name: sorted(held) for name, held in sorted(clocks.items())}
        out["parts"] = {**out["parts"], "c": found}
    return out


def _of_net(entry: list[Any], net: Callable[[str], str]) -> list[Any]:
    """An entry of ``parts["a"]`` with all of the net in the place of an alias."""
    target, texts, sources = entry
    reads: dict[str, set[str]] = {}
    for name, held in sources.items():
        reads.setdefault(net(name), set()).update(held if net(name) == name else [""])
    return [
        net(target),
        texts if net(target) == target else [""],
        {name: sorted(held) for name, held in sorted(reads.items())},
    ]


def index_range(type_text: str) -> str | None:
    """``7 downto 0`` of ``std_logic_vector(7 downto 0)``."""
    text = " ".join(_COMMENT_RE.sub(" ", type_text).split())
    found = _split_range(text[text.find("(") + 1 : -1]) if text.endswith(")") else None
    return " ".join(found) if found is not None else None


def _tests_edge(node: TSNode) -> bool:
    """Whether *node*, an index of a name, is in ``rising_edge(x(0))`` or ``x(0)'event``."""
    after = node.next_sibling
    if after is not None and after.type == "attribute" and b"event" in (after.text or b"").lower():
        return True
    above = node.parent
    for _ in range(8):
        above = above.parent if above is not None else None
        if above is not None and above.type == "name":
            return (above.text or b"").lower().split(b"(")[0].endswith(b"ing_edge")
    return False


def _low_high(own: Range) -> tuple[str, str]:
    return (own.left, own.right) if own.dir == "to" else (own.right, own.left)


def _attribute(own: Range, name: str) -> str | None:
    """``x'name`` for an array *x* with the range *own*."""
    low, high = _low_high(own)
    return {
        "range": f"{own.left} {own.dir} {own.right}",
        "reverse_range": f"{own.right} {_OPPOSITE[own.dir]} {own.left}",
        "left": _held(own.left),
        "right": _held(own.right),
        "low": _held(low),
        "high": _held(high),
        "length": f"({_held(high)}-{_held(low)}+1)",
    }.get(name)


class AliasReader:
    def __init__(self, source: bytes) -> None:
        self.source = source
        self.edits: list[tuple[int, int, str]] = []
        #: ``(line, name)`` -> message, for each use that cannot be read as the object.
        self.warnings: dict[tuple[int, str], str] = {}
        #: Row of an entity or package -> its aliases, each as :func:`element` reads it.
        self.shared: dict[int, dict[str, dict[str, Any]]] = {}
        #: Row of an architecture -> ``[object, range]``, the range that the elements of
        #: an object of another file are taken to have.
        self.assumed: dict[int, list[list[str]]] = {}
        self._row = 0
        self._entities: dict[str, _Region] = {}
        self._packages: dict[str, _Region] = {}

    # -- text ----------------------------------------------------------------

    def _raw(self, node: TSNode) -> str:
        return self.source[node.start_byte : node.end_byte].decode(errors="replace")

    def _plain(self, node: TSNode, region: _Region) -> str:
        """The text of *node* on one line, with no alias and no comment in it."""
        start = len(self.edits)
        self._visit(node, region)
        out, at = "", node.start_byte
        for lo, hi, text in self.edits[start:]:
            out += self.source[at:lo].decode(errors="replace") + text
            at = hi
        del self.edits[start:]
        out += self.source[at : node.end_byte].decode(errors="replace")
        return " ".join(_COMMENT_RE.sub(" ", out).split())

    def _replace(self, start: int, end: int, text: str) -> None:
        lines = self.source.count(b"\n", start, end)
        self.edits.append((start, end, text + "\n" * lines))

    # -- declarations --------------------------------------------------------

    def _range_of(self, node: TSNode | None, region: _Region) -> Range | None:
        """The one index range in a ``subtype_indication`` or an index in brackets."""
        if node is not None and node.type == "subtype_indication":
            name = next((c for c in node.children if c.type == "name"), None)
            node = _child(name, "parenthesis_group") if name is not None else None
        held = _child(node, "association_or_range_list") if node is not None else None
        parts = [c for c in held.children if c.is_named] if held is not None else []
        if len(parts) != 1 or parts[0].type != "simple_range":
            return None
        inside = [c for c in parts[0].children if c.type != "comment"]
        word = next((c for c in inside if self._raw(c).lower() in _OPPOSITE), None)
        if word is None or len(inside) != 3:
            return None
        left, right = (vhdl_name(self._plain(c, region)) for c in (inside[0], inside[-1]))
        return Range(left, self._raw(word).lower(), right)

    def _type(self, subtype: TSNode | None) -> str:
        """``byte_t`` or ``work.pk.byte_t``, without what is in brackets."""
        name = _child(subtype, "name")
        if name is None:
            return ""
        return "".join(self._raw(c) for c in name.children if c.type != "parenthesis_group").lower()

    def _declare(self, node: TSNode, region: _Region) -> None:
        names = _child(node, "identifier_list")
        if names is None:
            return
        holder = _child(node, "simple_mode_indication", "mode_indication") or node
        subtype = _child(holder, "subtype_indication")
        kind = "net" if _OBJECTS[node.type] else "object"
        found = _Object(kind, self._type(subtype), self._range_of(subtype, region))
        for name in names.children:
            if name.is_named:
                region.names[vhdl_name(self._raw(name))] = found

    def _on_alias(self, node: TSNode, region: _Region) -> None:
        parts = [c for c in node.children if c.is_named and c.type != "comment"]
        name = _child(node, "name")
        if len(parts) < 2 or name is None or parts[0].id == name.id:
            return
        subtype = _child(node, "subtype_indication")
        region.names[vhdl_name(self._raw(parts[0]))] = self._alias(name, subtype, region)

    def _around(self, node: TSNode) -> list[str]:
        """The labels of the generate statements and blocks around *node*."""
        out = []
        above = node.parent
        while above is not None:
            if above.type in _LABELLED:
                label = _child(_child(above, "label_declaration"), "label")
                out.append(vhdl_name(self._raw(label)).strip() if label is not None else "")
            above = above.parent
        return out[::-1]

    def _alias(self, name: TSNode, subtype: TSNode | None, region: _Region) -> _Declared:
        other = _Object("other")
        root = next((c for c in name.children if c.is_named), None)
        if (
            root is None
            or root.type in ("external_signal_name", "library_constant_std_logic")
            or root.type.startswith(("external", "library_type", "library_function"))
            or _child(name, "signature") is not None
            or self._raw(root).lower() in ("ieee", "std")
        ):
            return other
        head = region.find(vhdl_name(self._raw(root)))
        if isinstance(head, _Object) and head.kind == "other":
            return other
        text = self._plain(name, region)
        start = _HEAD_RE.match(text)
        if start is None:
            return other  # an operator
        if (path := external_path(start[1])) is not None:
            text = external_name(path.of_alias(self._around(name))) + text[start.end() :]
        steps = [c for c in name.children if c.is_named and c.id != root.id]
        part_of, own, target = text, None, None
        whole = head if not steps else None
        if isinstance(whole, _Alias):
            part_of, own = whole.part_of, whole.range
            target = whole.target_range if own else whole.seen
        elif isinstance(whole, _Object):
            target = whole.range
        elif steps and steps[-1].type == "parenthesis_group":
            sliced = self._range_of(steps[-1], region)
            if sliced is not None:
                # ``x(2 to 3)`` of an alias is ``v(5 downto 4)``: both ranges count.
                cut = _last_group(text)
                bounds = _split_range(text[cut + 1 : -1]) if cut > 0 else None
                if bounds is not None:
                    part_of = text[:cut].rstrip()
                target = bounds
                own = None if sliced == bounds else sliced
        given = self._range_of(subtype, region)
        assumed = whole.assumed if isinstance(whole, _Alias) else None
        if given is not None and head is None and not steps:
            assumed, target = (vhdl_name(text), given), given
        if given is not None:
            own = None if given == target else given
        elif (marked := self._type(subtype)).rpartition(".")[2] not in _BIT_TYPES and not (
            isinstance(whole, _Object) and whole.type == marked
        ):
            own, target = _UNKNOWN, None  # ``byte_t``: this file does not say its range
        seen = given or (own if own != _UNKNOWN else None) or target
        if seen is None and isinstance(whole, _Alias):
            seen = whole.seen
        means: dict[str, _Object | None] = {}
        for word in vhdl_identifiers(" ".join((text, *(own or ()), *(target or ())))):
            found = region.find(vhdl_name(word))
            means[vhdl_name(word)] = found if isinstance(found, _Object) else None
        target = target if own is not None else None
        return _Alias(text, part_of, own, target, seen, assumed, means)

    # -- uses ----------------------------------------------------------------

    def _seen(self, alias: _Alias, region: _Region) -> str | None:
        """What stands before the text of *alias* where it is used: ``""``, the package
        that holds what it names, or ``None`` if another net has that name here."""
        head = _HEAD_RE.match(alias.text)
        if head is None:
            return ""
        name = vhdl_name(head[1])
        meant, found = alias.means.get(name), region.find(name)
        if found is meant or (isinstance(found, _Object) and found.kind != "net"):
            return ""  # the graph knows no variable: the name is that of the net
        if alias.package is not None and meant is not None:
            return f"work.{alias.package}."
        return None if found is not None else ""

    def _on_name(self, node: TSNode, region: _Region) -> None:
        parts = [c for c in node.children if c.is_named and c.type != "comment"]
        if not parts:
            return
        found, last = self._named(parts, region)
        if not isinstance(found, _Alias):
            for part in parts[1:]:
                self._visit(part, region)
            return
        before = self._seen(found, region)
        if before is None:
            name = self._raw(node).split("\n")[0]
            line = node.start_point[0] + 1
            self.warnings[line, name] = (
                f"`{name}` is an alias of `{found.text}`, but that is another net here: "
                "a crossing through it may not be listed"
            )
            return
        rest = parts[last + 1 :]
        text, used = self._expand(found, parts, last, region)
        head = _HEAD_RE.match(found.text)
        if head and any(
            region.find(name) is not meant
            for name, meant in found.means.items()
            if name != vhdl_name(head[1]) and not before
        ):
            text = head[1]  # the ``k`` of ``v(k)`` is another one here
        end = rest[used - 1].end_byte if used else parts[last].end_byte
        self._replace(parts[0].start_byte, end, before + text)
        for part in rest[used:]:
            self._visit(part, region)

    def _named(self, parts: list[TSNode], region: _Region) -> tuple[_Declared | None, int]:
        """What the first of *parts* means, or ``work.pk.x``, and the last part of that."""
        first = vhdl_name(self._raw(parts[0]))
        found = region.find(first)
        if found is not None or len(parts) < 2 or parts[1].type != "selection":
            return found, 0
        path = [first]
        for part in parts[1:3]:
            if part.type == "selection":
                path.append(vhdl_name(self._raw(part).lstrip(". \t\r\n")))
        for at in (0, 1):
            package = self._packages.get(path[at]) if len(path) > at + 1 else None
            if package is not None and (at == 0 or first == "work"):
                return package.names.get(path[at + 1]), at + 1
        return None, 0

    def _expand(
        self, alias: _Alias, parts: list[TSNode], last: int, region: _Region
    ) -> tuple[str, int]:
        """The text for *alias*, the name to the *last* of *parts*, with the steps behind
        it, and how many of them are in it."""
        rest = parts[last + 1 :]
        own, target = alias.range, alias.target_range
        step = rest[0] if rest else None
        if step is None:
            return alias.text, 0
        if step.type == "attribute" and own is not None and own != _UNKNOWN:
            value = _attribute(own, self._raw(step).lstrip("' \t\r\n").lower())
            if value is not None:
                return value, 1
        if step.type != "parenthesis_group":
            return alias.text, 0
        used = 1
        while (
            self._range_of(rest[used - 1], region) is not None
            and used < len(rest)
            and rest[used].type == "parenthesis_group"
        ):
            used += 1  # ``x(3 downto 2)(2)`` is ``x(2)``
        step = rest[used - 1]
        if alias.assumed is not None:
            taken = [alias.assumed[0], " ".join(alias.assumed[1])]
            if taken not in (known := self.assumed.setdefault(self._row, [])):
                known.append(taken)
        if own is None:
            return alias.part_of + self._plain(step, region), used
        if target is None:
            if _tests_edge(step):
                name = vhdl_name(self._raw(parts[last]))
                self.warnings[step.start_point[0] + 1, name] = (
                    f"clock `{name}` is read as all of `{alias.text}`: the numbering of the "
                    "alias is not known"
                )
            return alias.text, used
        held = _child(step, "association_or_range_list")
        items = [c for c in held.children if c.is_named] if held is not None else []
        index = vhdl_name(self._plain(items[0], region)) if len(items) == 1 else ""
        mapped = _map_step(index, own, target)
        return (alias.text if mapped is None else f"{alias.part_of}({mapped})"), used

    # -- traversal -----------------------------------------------------------

    def _on_use(self, node: TSNode, region: _Region) -> None:
        for names in (c for c in node.children if c.type == "selected_name_list"):
            for name in (c for c in names.children if c.type == "selected_name"):
                path = [vhdl_name(self._raw(c)) for c in name.children if c.is_named]
                package = self._packages.get(path[-2]) if len(path) >= 2 else None
                if package is not None:
                    region.uses.append((package, path[-1]))

    def _on_unit(self, node: TSNode, context: _Region) -> None:
        named = [c for c in node.children if c.is_named and c.type != "comment"]
        if not named:
            return
        name = vhdl_name(self._raw(named[0]))
        region = _Region(outer=context)
        if node.type == "entity_declaration":
            self._entities[name] = region
        elif node.type == "architecture_definition":
            entity = _child(node, "name")
            region.outer = self._unit(self._entities, entity, context)
        elif node.type == "package_declaration":
            self._packages[name] = region
            region.package = name
        elif (package := self._packages.get(name)) is not None:
            region.outer = _Region(context, package.names, [*package.uses], name)
        self._row = node.start_point[0]
        self._children(node, region)
        if node.type in ("entity_declaration", "package_declaration"):
            found: dict[str, dict[str, Any]] = {}
            for alias, meant in region.names.items():
                if isinstance(meant, _Alias):
                    facts = {
                        "text": meant.text,
                        "part_of": meant.part_of,
                        "own": meant.range and list(meant.range),
                        "target": meant.target_range and list(meant.target_range),
                        "range": meant.seen and list(meant.seen),
                    }
                    found[alias] = {k: v for k, v in facts.items() if v is not None}
                    meant.package = region.package
            if found:
                self.shared[node.start_point[0]] = found

    def _unit(self, units: dict[str, _Region], name: TSNode | None, context: _Region) -> _Region:
        """The region of the unit *name*, seen with the ``use`` clauses of *context*."""
        text = vhdl_name(self._raw(name)).rpartition(".")[2] if name is not None else ""
        held = units.get(text)
        if held is None:
            return context
        return _Region(held.outer, held.names, [*context.uses, *held.uses])

    def _children(self, node: TSNode, region: _Region) -> None:
        for child in node.children:
            if child.is_named:
                self._visit(child, region)

    def _visit(self, node: TSNode, region: _Region) -> None:
        kind = node.type
        if kind == "name":
            self._on_name(node, region)
        elif kind == "design_unit":
            self._children(node, _Region())
        elif kind in _UNITS:
            self._on_unit(node, region)
        elif kind == "alias_declaration":
            self._on_alias(node, region)
        elif kind in _OBJECTS:
            self._children(node, region)
            self._declare(node, region)
        elif kind == "use_clause":
            self._on_use(node, region)
        elif kind in _SKIPPED:
            for name in node.children:
                if name.type == "identifier":
                    region.names[vhdl_name(self._raw(name))] = _Object("other")
                    break
        elif kind in ("subtype_declaration", "attribute_declaration"):
            if (declared := _child(node, "identifier")) is not None:
                region.names[vhdl_name(self._raw(declared))] = _Object("other")
        elif kind == "subtype_indication":
            for name in node.children:
                if name.type == "name":  # a type mark is none of ours, its bounds are
                    self._children(name, region)
                elif name.is_named:
                    self._visit(name, region)
        elif kind == "parameter_specification":
            self._children(node, region)
            if (declared := _child(node, "identifier")) is not None:
                region.names[vhdl_name(self._raw(declared))] = _Object("object")
        elif kind in ("association_element", "element_association"):
            self._on_association(node, region)
        elif kind in _REGIONS:
            if kind.startswith("subprogram"):
                self._declare_subprogram(node, region)
            self._children(node, _Region(region))
        else:
            self._children(node, region)

    def _declare_subprogram(self, node: TSNode, region: _Region) -> None:
        spec = _child(node, "function_specification", "procedure_specification")
        name = _child(spec, "identifier") if spec is not None else None
        if name is not None:
            region.names[vhdl_name(self._raw(name))] = _Object("other")

    def _on_association(self, node: TSNode, region: _Region) -> None:
        """``formal => actual``, ``choice => value``: the first is no use of an object of
        this scope, but for what is in brackets."""
        arrow = next((c for c in node.children if self._raw(c) == "=>"), None)
        for child in node.children:
            if not child.is_named:
                continue
            if arrow is None or child.start_byte > arrow.start_byte:
                self._visit(child, region)
            elif child.type == "name":
                self._children(child, region)


def _child(node: TSNode | None, *types: str) -> TSNode | None:
    if node is None:
        return None
    return next((c for c in node.children if c.type in types), None)


def _last_group(text: str) -> int:
    """Where the brackets that end *text* open, or -1."""
    depth = 0
    for at in range(len(text) - 1, -1, -1):
        depth += (text[at] == ")") - (text[at] == "(")
        if depth == 0:
            return at if text.endswith(")") else -1
    return -1


def _split_range(text: str) -> Range | None:
    found = re.fullmatch(r"(.+?)\s+(downto|to)\s+(.+)", text.strip(), re.IGNORECASE)
    return Range(vhdl_name(found[1]), found[2].lower(), vhdl_name(found[3])) if found else None


def without_aliases(root: TSNode, source: bytes) -> tuple[bytes, AliasReader | None]:
    """*source*, whose tree is *root*, with each use of an object alias replaced by what
    it names, and what else was found; ``None`` when there is no alias in it."""
    if not _ALIAS_RE.search(source):
        return source, None
    reader = AliasReader(source)
    reader._visit(root, _Region())
    if not reader.edits:
        return source, reader
    out, at = bytearray(), 0
    for start, end, text in reader.edits:
        out += source[at:start]
        out += text.encode()
        at = end
    return bytes(out + source[at:]), reader
