"""The values that the variable of a SystemVerilog ``for`` loop has (#797).

:func:`stepped` reads the header of a loop with any step, as ``[first, op, last, direction,
step]``, all texts: ``["0", "<", "8", "+", "2"]`` for ``for (int i = 0; i < 8; i += 2)``.
Pass 2 works the values out (:meth:`hdl_kgraph.graph.shapes.Shapes.loop_values`). The headers
of generate loops with a step of 1 have a form of their own, with the range of the values.
"""

from __future__ import annotations

import re

from hdl_kgraph.graph.selects import without_comments

_HEAD_RE = re.compile(
    r"for\s*\(\s*(?:[^;=()]*[\s\]])?(?P<v>\w+)\s*=\s*(?P<a>[^;]+?)\s*;"
    r"\s*(?P=v)\s*(?P<op><=|>=|<|>)(?!<|>)\s*(?P<b>[^;]+?)\s*;"
    r"\s*(?:(?P=v)\s*(?P<p1>\+\+|--)|(?P<p2>\+\+|--)\s*(?P=v)"
    r"|(?P=v)\s*(?P<p3>[+-])=\s*(?P<k3>[^;,]+?)"
    r"|(?P=v)\s*=\s*(?P=v)\s*(?P<p4>[+-])\s*(?P<k4>[^;,]+?))\s*\)\s*$"
)
#: What binds weaker than the comparison before it: ``i < 4 && en``.
_WEAKER_RE = re.compile(r"[&|^?=!]")


def stepped(head: str) -> tuple[str, list[str]] | None:
    """The variable of the loop with the header *head* (``for (...)``, up to its body) and
    its bounds; ``None`` for a loop of another form."""
    found = _HEAD_RE.search(without_comments(head))
    if found is None or _WEAKER_RE.search(found["b"]):
        return None
    way = (found["p1"] or found["p2"] or found["p3"] or found["p4"])[0]
    step = found["k3"] or found["k4"] or "1"
    if found["k4"] and re.search(r"[+-]|[<>&|^?]", step):
        return None  # ``i = i - 1 + 2``
    if (way == "+") != (found["op"][0] == "<"):
        return None
    return found["v"], [found["a"], found["op"], found["b"], way, step]
