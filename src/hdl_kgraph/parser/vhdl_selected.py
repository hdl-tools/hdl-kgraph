"""Names with a package in front (#804): ``pk.s`` behind ``use work.pk;``.

``pk.s`` looks like a field of a net ``pk``. So that the walker and pass 2 read it as they
read ``work.pk.s`` (#573), :func:`with_library` writes the library in front of it, on the same
line. A type, a component and a procedure stay as they are written: they are no nets.
"""

from __future__ import annotations

import re

from tree_sitter import Node as TSNode

from hdl_kgraph.names import vhdl_name

#: ``pk`` of ``use work.pk;``, of ``use work.pk.all;`` and behind a comma.
_USE_RE = re.compile(rb"(?:\buse|,)\s+work\s*\.\s*([a-z]\w*)", re.IGNORECASE)
#: What a name in these is of.
_NO_NET = frozenset(
    {"component_instantiation_statement", "procedure_call_statement", "subtype_indication"}
)


def with_library(root: TSNode, source: bytes) -> bytes:
    """*source*, whose tree is *root*, with ``work.`` in front of each name of a package that
    a ``use`` clause of the file names; not of one that the file declares otherwise."""
    packages = {m[1].lower() for m in _USE_RE.finditer(source)}
    if not packages or not re.search(
        rb"(?<![\w.])(?:" + b"|".join(packages) + rb")\s*\.\s*[a-z]", source, re.IGNORECASE
    ):
        return source
    declared: set[bytes] = set()
    found: list[tuple[str, int]] = []

    def text(node: TSNode) -> str:
        return source[node.start_byte : node.end_byte].decode(errors="replace")

    def visit(node: TSNode) -> None:
        if node.type in ("identifier_list", "label", "parameter_specification"):
            names = [node, *node.children] if node.type == "label" else node.children
            declared.update(vhdl_name(text(child).strip()).encode() for child in names)
        if node.type == "name":
            parts = [child for child in node.children if child.is_named]
            above = node.parent.type if node.parent is not None else ""
            if (
                len(parts) > 1
                and parts[0].type == "identifier"
                and parts[1].type == "selection"
                and above not in _NO_NET
                and not re.match(r"\s*'\s*\(", text(parts[-1]))  # ``pk.t'(a)``
            ):
                found.append((vhdl_name(text(parts[0])), node.start_byte))
        for child in node.children:
            visit(child)

    visit(root)
    out, at = bytearray(), 0
    for name, start in found:
        if name.encode() in packages - declared:
            out += source[at:start] + b"work."
            at = start
    return bytes(out + source[at:])
