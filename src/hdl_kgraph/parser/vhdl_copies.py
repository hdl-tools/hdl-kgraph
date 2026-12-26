"""What a VHDL concurrent assignment copies, bit by bit or field by field (#661, #664).

:func:`copies_of` gives ``(target, value)`` texts as :func:`~hdl_kgraph.graph.selects.
read_net_expr` reads them:

* ``w <= b & a;`` is ``w`` of ``{b,a}``, and so is ``(y, x) <= v;`` ``{y,x}`` of ``v``.
* ``w <= (1 => b, 0 => a);`` is ``w`` of ``{b,a}`` for a ``w`` that counts down: the choices
  number the elements in the direction of the target (IEEE 1076 9.3.3.3). With ``others``
  the range of the target must be numbers.
* ``r <= (en => b, data => a);`` is ``r.en`` of ``b`` and ``r.data`` of ``a``.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from tree_sitter import Node as TSNode

from hdl_kgraph.graph.const_expr import based_literals
from hdl_kgraph.graph.selects import vhdl_net_text
from hdl_kgraph.names import vhdl_name

#: The value of a field that is no copy of nets.
UNREAD = "?"
#: Elements of an aggregate that are written out for ``others``.
_MAX_ELEMENTS = 256

_AFTER_RE = re.compile(r"\bafter\b.*", re.IGNORECASE | re.DOTALL)
_COMMENT_RE = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)
_VECTOR_RE = re.compile(
    r"(?:ieee\.\w+\.)?(?:std_u?logic_vector|bit_vector|(?:unresolved_)?(?:un)?signed)\s*"
    r"\(\s*(?P<left>[^()]+?)\s+(?P<way>downto|to)\s+(?P<right>[^()]+?)\s*\)",
    re.IGNORECASE,
)


def _text(node: TSNode) -> str:
    return " ".join(_COMMENT_RE.sub(" ", (node.text or b"").decode(errors="replace")).split())


def _number(text: str) -> int | None:
    text = based_literals(text.strip()).replace("_", "")
    return int(text) if text.isdecimal() else None


def _aggregate(node: TSNode) -> list[tuple[list[str], str]] | None:
    """``(choices, value)`` of each element of the aggregate that *node* is alone, without
    choices for one by position; ``None`` for anything else."""
    while node.type != "element_association_list":
        inner = [c for c in node.children if c.is_named and c.type != "comment"]
        if len(inner) != 1 or node.type == "name":
            return None
        node = inner[0]
    out: list[tuple[list[str], str]] = []
    for element in node.children:
        if element.type != "element_association":
            continue
        parts = [c for c in element.children if c.type != "comment"]
        arrow = next((n for n, c in enumerate(parts) if _text(c) == "=>"), None)
        choices = [_text(c) for c in parts[: arrow or 0] if _text(c) != "|"]
        out.append(([vhdl_name(choice) for choice in choices], _text(parts[-1])))
    return out


def _elements(found: list[tuple[list[str], str]], type_text: str) -> str | None:
    """The aggregate *found* as a concatenation, for a target of the type *type_text*."""
    vector = _VECTOR_RE.fullmatch(type_text.strip())
    if vector is None:
        return None
    down = vector["way"].lower() == "downto"
    ends = _number(vector["left"]), _number(vector["right"])
    at: dict[int, str] = {}
    other: str | None = None
    if any(not choices for choices, _value in found):
        by_position = [value for choices, value in found if not choices]
        if ends[0] is None or len(by_position) + 1 != len(found) or found[-1][0] != ["others"]:
            return None
        for n, value in enumerate(by_position):
            at[ends[0] + (-n if down else n)] = value
        other = found[-1][1]
    for choices, value in found if other is None else ():
        for choice in choices:
            place = _number(choice)
            if choice == "others":
                other = value
            elif place is None or place in at:
                return None
            else:
                at[place] = value
    if other is not None:
        low, high = min(ends, key=lambda e: e or 0), max(ends, key=lambda e: e or 0)
        if low is None or high is None or high - low >= _MAX_ELEMENTS:
            return None
        if any(not low <= place <= high for place in at):
            return None
        at = {**dict.fromkeys(range(low, high + 1), other), **at}
    if not at or max(at) - min(at) + 1 != len(at):
        return None
    texts = [vhdl_net_text(at[place]) for place in sorted(at, reverse=down)]
    known = [text for text in texts if text is not None]
    return f"{{{','.join(known)}}}" if len(known) == len(texts) else None


def copies_of(
    target: TSNode, waveform: TSNode, type_of: Callable[[str], str]
) -> list[tuple[str, str]]:
    """See the module. *type_of*: the declared type of a net of the file. A value of
    :data:`UNREAD` is not understood; empty when nothing is."""
    to = _text(target)
    if "=>" in to:  # numbered in the direction of the type, not of the value
        return []
    left = vhdl_net_text(to)
    value = _AFTER_RE.sub("", _text(waveform))
    if left is None:
        return []
    right = vhdl_net_text(value)
    if right is not None:
        return [(left, right)]
    if target.type != "name" or "=>" not in value:
        return []
    elements = [c for c in waveform.children if c.type == "waveform_element"]
    if len(elements) != 1:
        return []
    held = next((c for c in elements[0].children if c.is_named), None)
    found = _aggregate(held) if held is not None else None
    if not found:
        return []
    if re.fullmatch(r"\w+", left):
        vector = _elements(found, type_of(left))
        if vector is not None:
            return [(left, vector)]
    fields = [choice for choices, _value in found for choice in choices]
    if any(not choices for choices, _value in found) or not all(
        re.fullmatch(r"[a-z]\w*", field) and field != "others" for field in fields
    ):
        return []
    type_text = type_of(re.split(r"\W", left)[0])
    if not type_text or _VECTOR_RE.fullmatch(type_text.strip()):
        return []  # an index that is a constant
    return [
        (f"{left}.{field}", vhdl_net_text(value) or UNREAD)
        for choices, value in found
        for field in choices
    ]
