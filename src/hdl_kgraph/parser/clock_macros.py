"""Clocks that a macro picks, and that another build picks otherwise.

A build without defines reads both branches of a conditional, but a use of a macro stands
for one text, that of a compile without defines (#511)::

    `define CAP clk_b
    `ifdef FPGA
    `define CAP clk_a
    `endif
    always_ff @(posedge `CAP) q <= d;       // clk_b

So a crossing that only the FPGA build has is not listed. :func:`mark` notes on the process,
the instance or the assignment that what it takes as a clock may be another net. It reads
the file once more with the other texts and compares the two: a macro for data, for the edge
or for a reset next to the clock makes no difference.

For a port and for an assignment only the linked design says whether a clock is behind it:
:func:`hdl_kgraph.storage.summaries.macro_clocks`.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import replace
from typing import Any

from hdl_kgraph.parser.base import FileIR
from hdl_kgraph.parser.preprocessor import LineOrigin, OtherText
from hdl_kgraph.parser.sv_normalize import TOKEN_RE
from hdl_kgraph.schema import EdgeKind, Node, NodeKind

#: The attribute of a node, a list of ``[what, macro, line, here, other, compiles]``.
#: *what* is ``""`` for the event of a process, the net that an assignment drives, or for
#: an instance its connection as ``[port name, position]``.
ATTR = "macro_clocks"

#: What a node takes: *what* -> the nets or, for a port, the expression.
_Taken = dict[tuple[str, str | int | None], frozenset[str]]


def describe(found: Sequence[Mapping[str, Any]], count: int) -> str:
    """The warning for the first *found* of *count* clocks (:func:`macro_clocks
    <hdl_kgraph.storage.summaries.macro_clocks>`), empty for none."""
    if not found:
        return ""
    named = [
        f"{e['file']}:{e['line']} (`{e['macro']}: {e['clock']} here, {e['other']} {e['compiles']})"
        for e in found
    ]
    if count > len(found):
        named.append(f"{count - len(found)} more")
    return (
        f"{count} clock(s) are picked by a macro that has another text in another build: "
        f"{', '.join(named)}. The crossings that only the other build has are not listed; "
        "build with its defines (-D) to see them"
    )


def mark(
    ir: FileIR,
    text: str,
    line_map: Sequence[LineOrigin],
    parse: Callable[[str, list[LineOrigin]], FileIR],
) -> None:
    """Note on the nodes of *ir*, the parse of *text*, what they take as a clock in a
    compile with another text of a macro. *parse* reads a text."""
    most = max((len(o.others.texts) for o in line_map if o.others is not None), default=0)
    if not most:
        return
    here = _taken(ir)
    nodes = {n.id: n for n in ir.nodes}
    for place in range(most):
        other_text, other_map, used = _with_others(text, line_map, place)
        there = _taken(parse(other_text, other_map))
        for node_id, taken in here.items():
            node = nodes[node_id]
            lines = [
                (line, used[node.file, line])
                for line in range(node.line_span[0], node.line_span[1] + 1)
                if (node.file, line) in used
            ]
            for (what, position), nets in taken.items() if lines else ():
                others = there.get(node_id, {}).get((what, position), frozenset())
                gone, new = nets - others, others - nets
                if not gone or not new:  # also a reset next to the clock, or none
                    continue
                line, by = _user(lines, new)
                key = [what, position] if node.kind is NodeKind.INSTANCE else what
                entry = [key, by.macro, line, _listed(gone), _listed(new), by.compiles]
                held = node.attrs.setdefault(ATTR, [])
                if entry not in held:
                    held.append(entry)


def _with_others(
    text: str, line_map: Sequence[LineOrigin], place: int
) -> tuple[str, list[LineOrigin], dict[tuple[str, int], OtherText]]:
    """*text* with the other text number *place* of each line that has so many, its line
    map, and those texts by source line."""
    lines = text.split("\n")
    out: list[str] = []
    origins: list[LineOrigin] = []
    used: dict[tuple[str, int], OtherText] = {}
    row = 0
    while row < len(line_map):
        origin = line_map[row]
        others = origin.others
        if others is None or place >= len(others.texts):
            out.append(lines[row])
            origins.append(origin if others is None else replace(origin, others=None))
            row += 1
            continue
        found = others.texts[place]
        used.setdefault((origin.file, origin.line), found)
        new = found.text.split("\n")
        out += new
        origins += [replace(origin, others=None, columns=None)] * len(new)
        row += others.rows
    return "\n".join([*out, *lines[row:]]), origins, used


def _taken(ir: FileIR) -> dict[str, _Taken]:
    """What each node of *ir* may take as a clock."""
    out: dict[str, _Taken] = defaultdict(dict)
    nodes = {n.id: n for n in ir.nodes}
    clocks: dict[str, set[str]] = defaultdict(set)
    for ref in ir.unresolved_refs:
        node = nodes.get(ref.src_id)
        if node is None:
            continue
        if ref.edge_kind is EdgeKind.CLOCKED_BY:
            clocks[node.id].update(_parts(node, "c", [ref.target_name]))
        elif ref.edge_kind is EdgeKind.CONNECTS and node.kind is NodeKind.INSTANCE:
            expr = "".join(str(ref.attrs.get("expr_text") or "").split())
            if expr:
                what = (str(ref.attrs.get("port_name") or ""), ref.attrs.get("position"))
                out[node.id][what] = frozenset({expr})
    for node in ir.nodes:
        if node.id in clocks:
            out[node.id]["", None] = frozenset(clocks[node.id])
        elif node.kind is NodeKind.PROCESS:
            for target, _op, reads, *_ in node.attrs.get("assigns") or ():
                before = out[node.id].get((target, None), frozenset())
                out[node.id][target, None] = before.union(_parts(node, "r", reads))
    return out


def _parts(node: Node, key: str, names: Collection[str]) -> Iterator[str]:
    """The *names* with the parts of them that the process *node* takes (``ck[0]``)."""
    parts = (node.attrs.get("parts") or {}).get(key) or {}
    for name in names:
        yield from (f"{name}{part}" for part in parts.get(name) or ("",))


def _user(lines: list[tuple[int, OtherText]], nets: Collection[str]) -> tuple[int, OtherText]:
    """Which of the *lines* has the macro that names *nets*: the one with all their words,
    else the first."""
    words = {match[0] for net in nets for match in TOKEN_RE.finditer(net)}
    for line, other in lines:
        if words <= {match[0] for match in TOKEN_RE.finditer(other.text)}:
            return line, other
    return lines[0]


def _listed(nets: Collection[str]) -> str:
    return ", ".join(sorted(nets))
