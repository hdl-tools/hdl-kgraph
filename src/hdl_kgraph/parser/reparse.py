"""Whether another reading of a file improves on the one at hand (#441).

With no defines, a file whose both-branches text does not parse is parsed
again from the text a compile without defines selects (#408). A file with a
real syntax error of its own has errors in both texts, so "it parses" cannot
decide between them. :func:`rejection` compares two parses of one file
instead. The new one replaces the old one only if

- it has fewer errors;
- each of its errors is at a source location the old text has an error at
  too, so none is new: what remains is wrong in shared code;
- no source line that declared design units or instances in the old parse,
  and that a compile without defines keeps, declares fewer in the new one: a
  parser that recovers differently from a remaining error does not lose
  graph content.

Two texts of one file differ in length and in what surrounds a line, so an
error is compared by the source line it starts on (through each text's line
map: a line of an included header is the header's, a line a macro expands to
is the line of the use), not by its position in the text or by its message.
The old text's error covers every line it could not read, not only its first:
where the parser gives up at a stray ``endmodule`` and skips to the middle of
the next module, an error the new text reports in the skipped part is not new.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator, Sequence
from itertools import zip_longest

from hdl_kgraph.parser.base import FileIR
from hdl_kgraph.parser.preprocessor import LineOrigin
from hdl_kgraph.schema import Node, NodeKind

#: A source line: ``(file, line)``.
_Site = tuple[str, int]

#: What a reading must not lose: design units (and classes) and instances.
_STRUCTURE = frozenset(
    {
        NodeKind.MODULE,
        NodeKind.INTERFACE,
        NodeKind.PROGRAM,
        NodeKind.PACKAGE,
        NodeKind.CLASS,
        NodeKind.INSTANCE,
    }
)


def rejection(
    new: FileIR,
    new_map: Sequence[LineOrigin],
    old: FileIR,
    old_map: Sequence[LineOrigin],
) -> str:
    """Why *new* does not improve on *old*, two parses of one file from
    different texts, each with its line map; ``""`` if it does."""
    if not new.parse_error_count:
        return ""
    if new.parse_error_count >= old.parse_error_count:
        return f"{new.parse_error_count} error(s) there"
    if len(new.error_rows) < new.parse_error_count:  # an internal parser error
        return f"an error there has no location: {new.parse_errors[-1]}"
    known = {site for rows in old.error_rows for site in _sites(rows, old_map)}
    for index, rows in enumerate(new.error_rows):
        site = _site(rows[0], new_map)
        if site not in known:
            detail = new.parse_errors[index : index + 1]
            return f"a new error there: {detail[0] if detail else '{}:{}'.format(*site)}"
    lost = _lost_shared(new, old)
    return f"it loses {_named(lost)}" if lost else ""


def avoided_error(
    new: FileIR,
    new_map: Sequence[LineOrigin],
    old: FileIR,
    old_map: Sequence[LineOrigin],
) -> str:
    """The first recorded error of *old* that starts where *new* has none."""
    remaining = {_site(rows[0], new_map) for rows in new.error_rows}
    for message, rows in zip_longest(old.parse_errors, old.error_rows[: len(old.parse_errors)]):
        if rows is None or _site(rows[0], old_map) not in remaining:
            return str(message)
    return ""


def dropped_alternatives(new: FileIR, old: FileIR) -> str:
    """The design units and instances of *old* on lines a compile without
    defines skips that *new* does not declare, by name."""
    kept = {_declared(n) for n in _structure(new)}
    return _named(
        [n for n in _structure(old) if n.attrs.get("conditional") and _declared(n) not in kept]
    )


def _structure(ir: FileIR) -> Iterator[Node]:
    return (n for n in ir.nodes if n.kind in _STRUCTURE)


def _lost_shared(new: FileIR, old: FileIR) -> list[Node]:
    """The design units and instances of *old* on lines every compile keeps,
    where *new* declares fewer on that line.

    By line, not by name or kind: text that does not parse is misread (a
    module header as an instance ``lib``, a module as nested in the one
    before it), and the better reading of a line is not a loss."""
    shared = [n for n in _structure(old) if not n.attrs.get("conditional")]
    before = Counter(_declared_at(n) for n in shared)
    after = Counter(_declared_at(n) for n in _structure(new))
    return [n for n in shared if after[_declared_at(n)] < before[_declared_at(n)]]


def _declared_at(node: Node) -> _Site:
    return node.file, node.line_span[0]


def _declared(node: Node) -> tuple[NodeKind, str, object, _Site]:
    # An instance also by the module it names: one line may hold both branches.
    return node.kind, node.name, node.attrs.get("target"), _declared_at(node)


def _named(nodes: Sequence[Node]) -> str:
    named = ", ".join(f"{n.kind.value} {n.name} at {n.file}:{n.line_span[0]}" for n in nodes[:3])
    return f"{named} and {len(nodes) - 3} more" if len(nodes) > 3 else named


def _site(row: int, line_map: Sequence[LineOrigin]) -> _Site:
    origin = line_map[min(row, len(line_map) - 1)]
    return origin.file, origin.line


def _sites(rows: tuple[int, int], line_map: Sequence[LineOrigin]) -> Iterator[_Site]:
    return (_site(row, line_map) for row in range(rows[0], rows[1] + 1))
