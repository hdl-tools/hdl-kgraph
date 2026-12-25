"""Stable node-id scheme.

Ids are human-readable and file-scoped, so an unrelated edit elsewhere in the
tree never changes them — the right granularity for M4's per-file incremental
rebuild. Paths are POSIX-style and relative to the build root.

* FILE nodes: ``file:{relpath}``
* FILELIST nodes: ``filelist:{relpath}``
* LIBRARY nodes: ``library:{name}`` (VHDL library names, stored form)
* Declarations: ``{relpath}::{kind}:{dotted_scope_path}`` — e.g.
  ``rtl/fifo.sv::module:fifo``, ``rtl/fifo.sv::port:fifo.clk``,
  ``rtl/top.v::instance:top.u_counter``
* Duplicate names within one file are disambiguated with ``@{start_line}``.
  Where that is taken too (three or more on one source line, or a header
  spliced more than twice), the source column follows:
  ``@{start_line}:{start_column}``, 1-based and in characters
  (:func:`unique_node_id`; #435, #489).
  Text a macro stands for is at the column of the (outermost) use in the file, so
  several declarations may share it: each after the first then appends ``#2``,
  ``#3``, … in the order they stand. All of it comes from the source, never from
  the preprocessed text, so an edit to an included header leaves it alone. Tcl,
  SDC and UPF have no column, as a loop runs one command several times (#264):
  ``@{start_line}#2``.
* Several files may define a module of one name and include the same header in
  it. What the header declares is then a node of its own in each of them, and
  the linker appends the file of the module: ``@in:{relpath}``, e.g.
  ``cap.svh::process:top.always@1@in:rtl/a.sv``. No other id has it (#512).
* Unresolved stubs (created by the pass-2 linker, global so every referrer
  converges on the same node): ``unresolved:{kind}:{name}``, with stub ports
  ``unresolved:port:{module}.{port}``.
* Elaborated nodes (M7 semantic enrichment, keyed by their full elaborated
  hierarchical path so a generate loop's unrolled iterations get distinct,
  stable ids that never collide with the single syntactic instance):
  ``elab:{kind}:{hierarchical_path}`` — e.g.
  ``elab:instance:top.g_leaf[0].u_leaf`` (SystemVerilog ``[i]`` indexing; VHDL
  ``for ... generate`` uses ``(i)`` and seeds the path with ``entity(arch)`` so
  an entity's architectures never collide —
  ``elab:instance:gen_top(rtl).g_leaf(0).u_leaf``).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from hdl_kgraph.schema import NodeKind

#: What precedes the file of the module in :func:`header_copy_id`.
_COPY_MARK = "@in:"


def file_node_id(relpath: str) -> str:
    """Id of the FILE node for *relpath*."""
    return f"file:{relpath}"


def filelist_node_id(relpath: str) -> str:
    """Id of the FILELIST node for *relpath*."""
    return f"filelist:{relpath}"


def library_node_id(name: str) -> str:
    """Id of the LIBRARY node for VHDL library *name* (as pass 1 stores it)."""
    return f"library:{name}"


def decl_node_id(relpath: str, kind: NodeKind, scope_path: str) -> str:
    """Id of a declaration at dotted *scope_path* (e.g. ``top.u_counter``)."""
    return f"{relpath}::{kind.value}:{scope_path}"


def unique_node_id(
    node_id: str, used: set[str], line: int, column: Callable[[], int] | None = None
) -> str:
    """*node_id*, or where *used* has it, the first free one with the declaration's
    *line*, its *column*, if there is one, and a counter (see above); adds the result
    to *used*.

    Every declaration of a file gets an id of its own: with a shared one only one
    node is left, with the edges of all of them (#435, #489)."""
    if node_id in used:
        node_id = f"{node_id}@{line}"
        if column is not None and node_id in used:
            node_id = f"{node_id}:{column()}"
        base, again = node_id, 1
        while node_id in used:
            again += 1
            node_id = f"{base}#{again}"
    used.add(node_id)
    return node_id


def header_copy_id(node_id: str, home: str) -> str:
    """The id of a header's declaration in the module *home* (a node id), when
    like-named modules of other files hold it too (#512).

    The module's file tells them apart, or its whole id where that says more
    (an interface, or the second module of the name in its file)."""
    relpath, _, rest = home.partition("::")
    plain = rest.startswith(f"{NodeKind.MODULE.value}:") and "@" not in rest
    return f"{node_id}{_COPY_MARK}{relpath if plain else home}"


def is_header_copy(node_id: str) -> bool:
    """Whether *node_id* may come from :func:`header_copy_id`; an escaped name
    can hold the mark too."""
    return _COPY_MARK in node_id


def stub_node_id(kind: NodeKind, name: str) -> str:
    """Id of an unresolved-stub node; shared by all referrers of *name*."""
    return f"unresolved:{kind.value}:{name}"


def elab_node_id(kind: NodeKind, hier_path: str) -> str:
    """Id of an elaboration-derived node (M7), keyed by hierarchical path."""
    return f"elab:{kind.value}:{hier_path}"


#: Starts the id of a :func:`package_net_id`.
PACKAGE_NET = "~net:"


def package_net_id(unit_id: str, name: str) -> str:
    """Id of the net that stands for ``pk::v`` (*name*) in the unit *unit_id* (#573)."""
    return f"{PACKAGE_NET}{unit_id}.{name}"


def is_placeholder(attrs: Mapping[str, Any]) -> bool:
    """Whether the node with *attrs* is one that the link made for a reference and no
    declaration: the stub of an unresolved name, or a :func:`package_net_id`."""
    return bool(attrs.get("unresolved") or attrs.get("refers_to"))


def is_named(attrs: Mapping[str, Any]) -> bool:
    """Whether the node with *attrs* can be found by its name alone: no
    :func:`is_placeholder`, no net of a package or of ``$unit`` (#573), which has no
    place in the hierarchy."""
    return not is_placeholder(attrs) and not attrs.get("shared")


def parse_node_id(node_id: str) -> tuple[NodeKind, str] | None:
    """Recover (kind, name) from a node id, or None for an unknown shape.

    The linker uses this to materialize a typed stub for an edge endpoint
    that no parser ever emitted as a node, so the graph never carries the
    attribute-less nodes networkx would otherwise auto-create.
    """
    if (
        "::" in node_id
    ):  # declaration: {relpath}::{kind}:{dotted_scope}[@line[:column[#n]]][@in:file]
        _, _, rest = node_id.partition("::")
        kind_text, sep, scope = rest.partition(":")
        if not sep:
            return None
        try:
            kind = NodeKind(kind_text)
        except ValueError:
            return None
        name = scope.split("@", 1)[0].rsplit(".", 1)[-1]
        return kind, name
    prefix, sep, rest = node_id.partition(":")
    if not sep:
        return None
    if prefix == "file":
        return NodeKind.FILE, rest.rsplit("/", 1)[-1]
    if prefix == "filelist":
        return NodeKind.FILELIST, rest.rsplit("/", 1)[-1]
    if prefix == "library":
        return NodeKind.LIBRARY, rest
    if prefix == "macro":
        return NodeKind.MACRO, rest.split("@", 1)[0]
    if prefix in ("unresolved", "elab"):
        kind_text, sep, name = rest.partition(":")
        if not sep:
            return None
        try:
            # An elaborated id's name is the last hierarchical-path segment.
            return NodeKind(kind_text), name.rsplit(".", 1)[-1] if prefix == "elab" else name
        except ValueError:
            return None
    return None
