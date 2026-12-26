"""VHDL parser backend (M3).

Implementation notes:

* Grammar: ``jpt13653903/tree-sitter-vhdl`` (the PyPI ``tree-sitter-vhdl``
  package); see docs/internals/grammar-bakeoff.md for the decision and its caveats.
  The tree is walked manually with a ``node.type`` dispatch table, mirroring
  :mod:`hdl_kgraph.parser.systemverilog`; node-type names and subtree shapes
  were confirmed with ``scripts/grammar_bakeoff.py --dump-tree``.
* Basic VHDL identifiers are case-insensitive: every extracted name is
  normalized to lowercase in this layer (not the grammar), with the original
  casing preserved in ``attrs["original_name"]`` when it differed; so are
  node ids and qualified names. An extended identifier (``\\N_Ext\\``) is
  case-sensitive and is kept as written, backslashes included, wherever a
  name is (:func:`hdl_kgraph.names.vhdl_name`, #436).
* The grammar lexes identifiers it knows from the standard libraries as
  ``library_type``/``library_namespace``/``library_constant_*`` rather than
  ``identifier`` (e.g. a generic named ``WIDTH``), so names are extracted
  from *named children's text*, never by node type alone.
* M3 extracts ENTITY, ARCHITECTURE (+IMPLEMENTS ref), VHDL_PACKAGE /
  PACKAGE_BODY, CONFIGURATION (+BINDS refs), CONTEXT, generics→PARAMETER,
  ports, signals, processes, functions/procedures, and all three
  instantiation styles (component / direct entity / configuration), with
  USES_PACKAGE refs from ``use`` clauses.
* Component declarations are deliberately **not** graph nodes (the schema has
  no COMPONENT kind): an instantiation via a component records
  ``attrs["style"] = "component"`` on its INSTANTIATES ref and the pass-2
  linker resolves it — through the BINDS data of a CONFIGURATION or of a
  configuration specification in the architecture when one applies, else by
  default binding (a like-named entity, then a case-insensitive
  cross-language match). Their subtrees are skipped so a component's ports
  never masquerade as the architecture's; the unit around one has their names
  in order (``attrs["components"]``, #696), for connections by position,
  and its generics with their defaults (#697).
* Component bindings (#686): each component configuration of a
  configuration declaration, at any depth of ``for g`` blocks, and each
  configuration specification in an architecture, block or generate
  statement is a BINDS ref of ``role="binding"``. Which instances it binds is
  decided in pass 2 (:mod:`hdl_kgraph.graph.vhdl_bindings`).
* Object aliases (#691) are replaced by what they name before the walk
  (:mod:`hdl_kgraph.parser.vhdl_alias`).
* Library/work mapping happens in the pipeline: :meth:`VhdlParser.parse`
  takes the file's library name and stamps it on every design-unit node as
  ``attrs["library"]``.
* Files with tree-sitter ERROR nodes still yield partial results; the error
  count is reported in ``FileIR.parse_error_count``.
* M5 — dataflow and clocks: process bodies emit DRIVES refs for signal
  assignment targets and READS for every other referenced name (root
  identifier only; ``rec.field`` reads ``rec``; an indexed/called name
  ``f(x)`` reads ``f`` — indexing and calls are syntactically identical in
  VHDL, a documented approximation). Sensitivity-list names are READS with
  ``role="sensitivity"``. ``rising_edge(x)``/``falling_edge(x)`` anywhere in
  the body → CLOCKED_BY at 1.0 (``evidence: "edge_function"``), and so do
  ``clk'event and clk = '1'`` and ``wait until clk = '1'`` (#646); without one,
  a two-name sensitivity list with a unique clk/clock-pattern name →
  CLOCKED_BY at 0.4. Reset-pattern names (rst/reset/clr/clear) in the
  sensitivity list or reads → RESETS at 0.4 (``evidence: "name"``).
  Architecture-level concurrent signal assignments become PROCESS nodes
  named ``assign@<line>`` (``style="concurrent_assignment"``) with the same
  DRIVES/READS treatment. Process variables (``:=``) are local: no
  edge names them. These refs resolve in pass 2
  against the enclosing unit's PORT/SIGNAL children.
* A concurrent assignment that waits for a clock edge, ``q <= '0' when rst =
  '1' else d when rising_edge(clk);``, is a register (#519): CLOCKED_BY its
  clock, which it does not read, RESETS from the constants loaded before the
  edge (:mod:`hdl_kgraph.parser.vhdl_register`).
* What a process or an assignment gives its signals is in the attrs ``assigns`` and
  ``cond_reads``, as for SystemVerilog (:mod:`hdl_kgraph.parser.vhdl_process`, #796).
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import tree_sitter_vhdl
from tree_sitter import Language as TSLanguage
from tree_sitter import Node as TSNode
from tree_sitter import Parser as TSParser

from hdl_kgraph.graph import protocols
from hdl_kgraph.graph.selects import (
    closing,
    is_part_copy,
    nets_in,
    read_net_expr,
    vhdl_select,
)
from hdl_kgraph.ids import decl_node_id, file_node_id, unique_node_id
from hdl_kgraph.names import (
    EXTENDED_ID,
    plain_name,
    plain_names,
    read_external_names,
    read_new_words,
    vhdl_identifiers,
    vhdl_name,
    without_comments,
)
from hdl_kgraph.parser.base import (
    RESET_NAME_RE,
    SCOPED_KINDS,
    FileIR,
    UnresolvedRef,
    _WalkerBase,
    error_snippet,
    loop_nets,
    validate_grammar,
)
from hdl_kgraph.parser.vhdl_alias import without_aliases
from hdl_kgraph.parser.vhdl_copies import UNREAD, copies_of
from hdl_kgraph.parser.vhdl_process import (
    Reader,
    constant_elements,
    read_assignment,
    read_expression,
    read_process,
)
from hdl_kgraph.parser.vhdl_register import CLOCK_NAME_RE as _CLOCK_NAME_RE
from hdl_kgraph.parser.vhdl_register import (
    ClockedAssignment,
    edge_function,
    is_library_name,
    named_children,
    net_root,
    net_text,
    process_clocks,
    read_register,
)
from hdl_kgraph.parser.vhdl_selected import with_library
from hdl_kgraph.parser.vhdl_values import ProcessValues, constants_of
from hdl_kgraph.schema import (
    CONFIDENCE_HEURISTIC,
    CONFIDENCE_RESOLVED,
    Edge,
    EdgeKind,
    Language,
    Node,
    NodeKind,
)

SUFFIXES = frozenset({".vhd", ".vhdl"})

VHDL_LANGUAGE = TSLanguage(tree_sitter_vhdl.language())

DEFAULT_LIBRARY = "work"


_AFTER_RE = re.compile(r"\bafter\b.*", re.IGNORECASE | re.DOTALL)
#: A selected name ``lib.unit``, split at its last dot outside an extended
#: identifier.
_SELECTED_RE = re.compile(rf"(.+)\.({EXTENDED_ID}|[^.\\]*)", re.DOTALL)

#: The concurrent statements that open a level of the design hierarchy
#: inside an architecture (#352): a ``for ... generate`` (its body is one
#: block per iteration), an ``if`` / ``case ... generate`` and a ``block``.
#: Each is labelled (the label is mandatory in VHDL).
_LOOP_GENERATE = "for_generate_statement"
_SCOPE_STATEMENTS = frozenset(
    {_LOOP_GENERATE, "if_generate_statement", "case_generate_statement", "block_statement"}
)
#: What holds the declarations and statements of one arm of a generate.
_GENERATE_BODIES = frozenset({"generate_body", "case_generate_body"})
#: What a specification in it speaks of the declarations of.
_DECLARATIVE_REGIONS = _GENERATE_BODIES | {
    "architecture_definition",
    "block_statement",
    "entity_declaration",
    "package_declaration",
}
#: Where the upward climb for those statements stops.
_SCOPE_STOP = frozenset({"architecture_definition", "design_unit"})
#: The arms of a conditional generate, each with its own alternative label.
_GENERATE_ARMS = frozenset(
    {"if_generate", "elsif_generate", "else_generate", "case_generate_alternative"}
)
#: The signal assignments of a process. ``a <= release;`` neither writes nor reads.
_SEQUENTIAL_ASSIGNMENTS = frozenset(
    {
        "simple_waveform_assignment",
        "conditional_signal_assignment",
        "selected_waveform_assignment",
        "simple_force_assignment",
        "selected_force_assignment",
    }
)
#: The attributes of an object that its declaration tells.
_TYPE_ATTRIBUTES = frozenset(
    {
        "ascending",
        "element",
        "high",
        "left",
        "length",
        "low",
        "range",
        "reverse_range",
        "right",
        "subtype",
    }
)
#: A label or loop parameter, basic or extended.
_ID = rf"(?:[A-Za-z]\w*|{EXTENDED_ID})"
#: A select by constants, one element or field at a time.
_STEP_SELECT_RE = re.compile(r"(?:\[\w+\]|\.\w+)+")
#: A ``for ... generate`` header with literal bounds (#349):
#: ``gen_blk : for i in 0 to 3 generate``.
_LOOP_RANGE_RE = re.compile(
    rf"\s*{_ID}\s*:\s*for\s+{_ID}\s+in\s+(\d+)\s+(to|downto)\s+(\d+)\s+generate\b",
    re.IGNORECASE,
)
#: A ``for ... generate`` header with symbolic bounds (#370):
#: ``gen_p : for i in 0 to N - 1 generate``.
_LOOP_EXPR_RE = re.compile(
    rf"\s*{_ID}\s*:\s*for\s+{_ID}\s+in\s+(.+?)\s+(to|downto)\s+(.+?)\s+generate\b",
    re.IGNORECASE | re.DOTALL,
)


def _line_span(node: TSNode) -> tuple[int, int]:
    return (node.start_point[0] + 1, node.end_point[0] + 1)


@dataclass
class _Scope:
    """One level of the declaration-scope stack."""

    node_id: str
    path: str  # dotted qualified-name prefix ("" for file scope)
    port_index: int = 0
    param_index: int = 0

    def child_path(self, name: str) -> str:
        return f"{self.path}.{name}" if self.path else name


#: The path of an external name, ``<<signal .tb.u.q : std_logic>>`` (§8.7).
_EXTERNAL_NAME_RE = re.compile(r"<<\s*(?:signal|constant|variable)\b([^:>]*)", re.IGNORECASE)


def _record_external_names(ir: FileIR, text: str) -> None:
    """Record the external names of *text* as ``member_names`` (``u.q`` for
    ``.tb.u.q``) of the file's first declaration (its FILE node, if it has
    none), by which an element counts as read wherever the name stands (#548)."""
    names = set()
    for path in _EXTERNAL_NAME_RE.findall(text):
        before = ""
        for name in vhdl_identifiers(path):
            names.add(f"{before}.{vhdl_name(name)}")
            before = vhdl_name(name)
    if names:
        ir.nodes[min(1, len(ir.nodes) - 1)].attrs["member_names"] = sorted(names)


_GENERICS_RE = re.compile(r"\bgeneric\s*(?=\()", re.IGNORECASE)
_DECLARED_RE = re.compile(r"(\w+(?:\s*,\s*\w+)*)\s*:(?!=)|\bfor\s+(\w+)\s+in\b", re.IGNORECASE)


def _record_index_locals(ir: FileIR, text: str) -> None:
    """Record as ``index_locals`` of the architectures of *text* the names in an index of
    an external name that may be no generic there: the file declares one that is none, or
    a loop has it (#727)."""
    used = {
        vhdl_name(word)
        for path in _EXTERNAL_NAME_RE.findall(text)
        for index in re.findall(r"\(([^()]*)", path)
        for word in re.findall(r"[A-Za-z]\w*", index)
    }
    if not used:
        return
    plain = re.sub(r"--[^\n]*", "", text)
    for clause in reversed(list(_GENERICS_RE.finditer(plain))):
        end = closing(plain, clause.end())
        plain = plain[: clause.end()] + plain[end:] if end > 0 else plain
    declared = {
        vhdl_name(name.strip())
        for names, var in _DECLARED_RE.findall(plain)
        for name in (names or var).split(",")
    }
    if held := sorted(used & declared):
        for node in ir.nodes:
            if node.kind is NodeKind.ARCHITECTURE:
                node.attrs["index_locals"] = held


@dataclass
class _UseClause:
    """A pending ``use`` clause awaiting its design unit."""

    library: str | None
    package: str
    symbol: str
    span: tuple[int, int]


class _Walker(_WalkerBase[_Scope]):
    #: VHDL descends into an ERROR subtree: its grammar wraps whole intact
    #: regions (often the entire design_file) in a single ERROR node, so
    #: skipping — the SV strategy — would discard salvageable declarations.
    ERROR_POLICY = "descend"

    def __init__(self, ir: FileIR, relpath: str, source: bytes, library: str) -> None:
        self.ir = ir
        self.relpath = relpath
        self.source = source
        self.library = library
        self.scopes: list[_Scope] = []
        self._used_ids: set[str] = set()
        # ``use`` clauses precede the design unit they contextualize; they are
        # buffered here and flushed onto the next unit node (VHDL context
        # clauses apply to the following library unit only).
        self._pending_uses: list[_UseClause] = []
        # Libraries made visible by ``library`` clauses, to tell ``use
        # lib.pkg`` apart from ``use pkg.symbol``.
        self._known_libraries: set[str] = {DEFAULT_LIBRARY, "std", "ieee", library}
        #: The signals and ports of the file, for the facts of a register whose
        #: net has the name of a library's object (#624).
        self._nets: set[str] = set()
        #: The number of each generate arm and block met so far in the
        #: architecture that starts at a byte (:meth:`_add_scope`, #476).
        self._block_numbers: dict[int, dict[tuple[int, int], int]] = defaultdict(dict)
        #: The object aliases of the entities and packages of the file (#691).
        self.aliases: dict[int, dict[str, dict[str, Any]]] = {}
        self.assumed_ranges: dict[int, list[list[str]]] = {}
        #: The architecture that is read: its first node and its entity.
        self._architecture: tuple[int, str] = (0, "")
        #: By name, the entity and the signals of each architecture (:meth:`_tell_apart`).
        self._architectures: dict[str, list[tuple[str, list[Node]]]] = {}

    # -- small helpers -------------------------------------------------------

    def _norm(self, node: TSNode) -> str:
        return vhdl_name(self._text(node))

    def _named_texts(self, node: TSNode) -> list[str]:
        """Texts of named children — identifiers regardless of how they lexed."""
        return [self._text(c) for c in node.children if c.is_named]

    def _unit_name(self, node: TSNode) -> str:
        """The declared name of a design unit: its first named leaf child."""
        for child in node.children:
            if child.is_named and child.child_count == 0:
                return self._text(child)
        return ""

    def _new_node(self, kind: NodeKind, name: str, ts_node: TSNode, **attrs: object) -> Node:
        """Create a node (name as :func:`vhdl_name` stores it) in the current
        scope + DECLARES edge."""
        stored = vhdl_name(name)
        if stored != name and name[1:-1] != stored:
            attrs["original_name"] = name
        qualified = self.scope.child_path(stored)
        node_id = unique_node_id(
            decl_node_id(self.relpath, kind, qualified),
            self._used_ids,
            ts_node.start_point[0] + 1,
            lambda: self._column(ts_node),
        )
        if kind in (NodeKind.SIGNAL, NodeKind.PORT):
            self._nets.add(stored)
        if kind in SCOPED_KINDS:
            self._add_scope(ts_node, attrs)
        node = Node(
            id=node_id,
            kind=kind,
            name=stored,
            qualified_name=qualified,
            file=self.relpath,
            line_span=_line_span(ts_node),
            language=Language.VHDL,
            attrs={k: v for k, v in attrs.items() if v is not None},
        )
        self.ir.nodes.append(node)
        self.ir.local_edges.append(
            Edge(src=self.scope.node_id, dst=node.id, kind=EdgeKind.DECLARES)
        )
        return node

    def _ref(
        self,
        kind: EdgeKind,
        src_id: str,
        target: str,
        ts_node: TSNode,
        confidence: float = CONFIDENCE_RESOLVED,
        **attrs: object,
    ) -> None:
        self.ir.unresolved_refs.append(
            UnresolvedRef(
                edge_kind=kind,
                src_id=src_id,
                target_name=vhdl_name(target),
                line_span=_line_span(ts_node),
                attrs={k: v for k, v in attrs.items() if v is not None},
                confidence=confidence,
            )
        )

    # -- traversal -----------------------------------------------------------

    def _record_parse_error(self, node: TSNode) -> None:
        line = node.start_point[0] + 1
        if node.is_missing:
            message = f"missing `{node.type}`"
        else:
            message = f"syntax error near `{error_snippet(self._text(node))}`"
        self.ir.record_parse_error(f"{self.relpath}:{line}: {message}")

    def _visit_in_scope(self, node: TSNode, scope_node: Node) -> None:
        self.scopes.append(_Scope(node_id=scope_node.id, path=scope_node.qualified_name))
        try:
            self._visit_children(node)
        finally:
            self.scopes.pop()

    # -- context clauses -----------------------------------------------------

    def _on_library_clause(self, node: TSNode) -> None:
        names = self._child(node, "logical_name_list")
        if names is not None:
            self._known_libraries.update(vhdl_name(t) for t in self._named_texts(names))

    def _on_use_clause(self, node: TSNode) -> None:
        name_list = self._child(node, "selected_name_list") or node
        for selected in self._children(name_list, "selected_name", "name"):
            parts = [vhdl_name(t) for t in self._named_texts(selected)]
            if not parts:
                continue
            library: str | None = None
            if len(parts) >= 3:
                library, package, symbol = parts[0], parts[1], parts[-1]
            elif len(parts) == 2 and parts[0] in self._known_libraries:
                # ``use work.util_pkg;`` — the package itself, no symbol.
                library, package, symbol = parts[0], parts[1], "all"
            elif len(parts) == 2:
                # ``use util_pkg.foo;`` — already-visible package + symbol.
                package, symbol = parts[0], parts[1]
            else:
                package, symbol = parts[0], "all"
            self._pending_uses.append(
                _UseClause(
                    library=library,
                    package=package,
                    symbol=symbol,
                    span=_line_span(selected),
                )
            )
        unit = next((n for n in self.ir.nodes if n.id == self.scope.node_id), None)
        if unit is not None and unit.kind is not NodeKind.FILE:
            self._flush_uses(unit, node)  # one inside a unit is not for the next (#696)

    def _flush_uses(self, unit: Node, ts_node: TSNode) -> None:
        for use in self._pending_uses:
            library = use.library or self.library
            # ``work`` means the referrer's own library.
            if library == DEFAULT_LIBRARY:
                library = self.library
            self.ir.unresolved_refs.append(
                UnresolvedRef(
                    edge_kind=EdgeKind.USES_PACKAGE,
                    src_id=unit.id,
                    target_name=use.package,
                    line_span=use.span,
                    attrs={"library": library, "symbol": use.symbol},
                )
            )
        self._pending_uses.clear()

    # -- design units ----------------------------------------------------------

    def _on_entity(self, node: TSNode) -> None:
        name = self._unit_name(node)
        if not name:
            self._visit_children(node)
            return
        row = node.start_point[0]
        entity = self._new_node(
            NodeKind.ENTITY,
            name,
            node,
            library=self.library,
            aliases=self.aliases.get(row),
            alias_ranges=self.assumed_ranges.get(row),
        )
        self._constants(entity, node)
        self._flush_uses(entity, node)
        self._visit_in_scope(node, entity)

    def _on_architecture(self, node: TSNode) -> None:
        name = self._unit_name(node)
        entity_node = self._child(node, "name")
        of_entity = vhdl_name(self._text(entity_node)) if entity_node is not None else ""
        if not name:
            self._visit_children(node)
            return
        arch = self._new_node(
            NodeKind.ARCHITECTURE,
            name,
            node,
            library=self.library,
            of_entity=of_entity or None,
            alias_ranges=self.assumed_ranges.get(node.start_point[0]),
        )
        self._constants(arch, node)
        self._flush_uses(arch, node)
        if of_entity:
            self._ref(EdgeKind.IMPLEMENTS, arch.id, of_entity, node, library=self.library)
        first = len(self.ir.nodes)
        self._architecture = first, of_entity
        self._visit_in_scope(node, arch)
        self._architecture = 0, ""
        self._tell_apart(arch.name, of_entity, self.ir.nodes[first:])
        if node.has_error and any("blocks" in n.attrs for n in self.ir.nodes[first:]):
            arch.attrs["blocks_unsure"] = True  # as the SV parser does (#476)

    def _tell_apart(self, name: str, of_entity: str, nodes: list[Node]) -> None:
        """``attrs["architecture_of"]``, the entity, of the signals of each architecture
        *name* when the file has several: each may have constants of its own (#664)."""
        held = self._architectures.setdefault(name, [])
        held.append((of_entity, [n for n in nodes if n.kind is NodeKind.SIGNAL]))
        for entity, signals in held if len(held) > 1 else ():
            for signal in signals:
                signal.attrs["architecture_of"] = entity

    def _on_package(self, node: TSNode) -> None:
        # ``package_declaration`` is a package header; the *body* is the
        # grammar's ``package_definition`` (it carries the ``body`` keyword).
        is_body = node.type == "package_definition"
        name = self._unit_name(node)
        if not name:
            self._visit_children(node)
            return
        kind = NodeKind.PACKAGE_BODY if is_body else NodeKind.VHDL_PACKAGE
        attrs: dict[str, object] = {
            "library": self.library,
            "aliases": self.aliases.get(node.start_point[0]),
            "alias_ranges": self.assumed_ranges.get(node.start_point[0]),
        }
        if is_body:
            attrs["of_package"] = vhdl_name(name)
        pkg = self._new_node(kind, name, node, **attrs)
        if not is_body:
            self._constants(pkg, node)
        self._flush_uses(pkg, node)
        self._visit_in_scope(node, pkg)

    @staticmethod
    def _constants(unit: Node, node: TSNode) -> None:
        """``attrs["constants"]`` of the entity, architecture or package *unit* (#664)."""
        if found := constants_of(node):
            unit.attrs["constants"] = found

    def _on_context(self, node: TSNode) -> None:
        name = self._unit_name(node)
        if not name:
            return
        ctx = self._new_node(NodeKind.CONTEXT, name, node, library=self.library)
        self._flush_uses(ctx, node)

    # -- entity items ----------------------------------------------------------

    def _on_generic_clause(self, node: TSNode) -> None:
        self._interface_items(node, NodeKind.PARAMETER)

    def _on_port_clause(self, node: TSNode) -> None:
        self._interface_items(node, NodeKind.PORT)

    def _interface_items(self, clause: TSNode, kind: NodeKind) -> None:
        interface_list = self._child(clause, "interface_list")
        if interface_list is None:
            return
        for decl in interface_list.children:
            if not decl.is_named:
                continue
            names = self._child(decl, "identifier_list")
            mode_ind = self._child(decl, "simple_mode_indication", "mode_indication")
            if names is None:
                continue
            direction = None
            type_text = None
            default = None
            if mode_ind is not None:
                mode = self._child(mode_ind, "mode")
                # VHDL's default port mode is ``in``.
                direction = self._text(mode).lower() if mode is not None else "in"
                subtype = self._child(mode_ind, "subtype_indication")
                type_text = self._text(subtype) if subtype is not None else None
                init = self._child(mode_ind, "initialiser")
                if init is not None:
                    default = self._text(init).removeprefix(":=").strip()
            for name in self._named_texts(names):
                if kind is NodeKind.PORT:
                    self._new_node(
                        NodeKind.PORT,
                        name,
                        decl,
                        direction=direction,
                        type_text=type_text,
                        index=self.scope.port_index,
                    )
                    self.scope.port_index += 1
                else:
                    self._new_node(
                        NodeKind.PARAMETER,
                        name,
                        decl,
                        is_generic=True,
                        type_text=type_text,
                        default=default,
                        index=self.scope.param_index,
                    )
                    self.scope.param_index += 1

    # -- architecture items ------------------------------------------------------

    def _on_signal(self, node: TSNode) -> None:
        names = self._child(node, "identifier_list")
        if names is None:
            return
        subtype = self._child(node, "subtype_indication")
        type_text = self._text(subtype) if subtype is not None else None
        for name in self._named_texts(names):
            self._new_node(NodeKind.SIGNAL, name, node, type_text=type_text)

    def _on_attribute_specification(self, node: TSNode) -> None:
        """``attribute ASYNC_REG of s1, s2 : signal is "TRUE";`` is a hint on these signals and
        ports of the same declarative part, as ``(* ASYNC_REG = "TRUE" *)`` is (#802)."""
        what = self._child(node, "entity_specification")
        key = self._child(node, "attribute_identifier")
        names = self._child(what, "entity_name_list") if what is not None else None
        if what is None or key is None or names is None:
            return
        if self._text(what)[len(self._text(names)) :].strip(" \t\r\n:").lower() != "signal":
            return
        value = named_children(node)[-1]
        around = node.parent
        while around is not None and around.type not in _DECLARATIVE_REGIONS:
            around = around.parent
        first = around.start_point[0] + 1 if around is not None else 1
        prefix = self.scope.child_path("")
        attribute = vhdl_name(self._text(key))
        declared = {
            found.name: found  # the last one: an inner region hides the names around it
            for found in self.ir.nodes
            if found.kind in (NodeKind.SIGNAL, NodeKind.PORT)
            and found.qualified_name == prefix + found.name
            and found.line_span[0] >= first
        }
        word = self._text(names).strip().lower()
        for name, found in declared.items():
            held = found.attrs.get("attributes") or {}
            if word == "others":
                named = attribute not in held
            else:
                named = word == "all" or name in {
                    vhdl_name(self._text(n)) for n in named_children(names)
                }
            if named:
                text = self._text(value).strip().strip('"')
                found.attrs["attributes"] = dict(sorted({**held, attribute: text}.items()))

    def _on_component_declaration(self, node: TSNode) -> None:
        # Deliberately not a graph node, and not descended into: a component's
        # ports must not be attributed to the enclosing architecture. The
        # linker resolves component instantiations by name / configuration.
        #
        # The unit has the names of its ports in order (its ``components`` attr):
        # what an instance connects by position goes by them (#696).
        # The first name: the grammar has another type for one that a library uses (``ge``).
        kinds = ("identifier", "library_")
        name = next((c for c in node.children if c.type.startswith(kinds)), None)
        unit = next((n for n in self.ir.nodes if n.id == self.scope.node_id), None)
        if name is None or unit is None:
            return
        body = self._child(node, "component_body")
        # So do the generics, each with its default (#697).
        record: dict[str, Any] = {
            "blocks": self._block_numbers_of(node),
            "ports": [port for port, _default in self._component_items(body, "port_clause")],
        }
        if generics := self._component_items(body, "generic_clause"):
            record["generics"] = generics
        held = unit.attrs.setdefault("components", {})
        held.setdefault(self._norm(name), []).append(record)

    def _component_items(self, body: TSNode | None, clause: str) -> list[list[str | None]]:
        """``[name, default]`` of the ports or generics in *clause* of a component."""
        found = self._child(body, clause) if body is not None else None
        items = self._child(found, "interface_list") if found is not None else None
        out: list[list[str | None]] = []
        for decl in items.children if items is not None else ():
            names = self._child(decl, "identifier_list")
            mode = self._child(decl, "simple_mode_indication", "mode_indication")
            init = self._child(mode, "initialiser") if mode is not None else None
            default = self._text(init).removeprefix(":=").strip() if init is not None else None
            for name in self._named_texts(names) if names is not None else ():
                out.append([vhdl_name(name), default])
        return out

    def _on_process(self, node: TSNode) -> None:
        label_decl = self._child(node, "label_declaration")
        label = self._child(label_decl, "label") if label_decl is not None else None
        name = self._text(label) if label is not None else f"process@{node.start_point[0] + 1}"
        sensitivity = None
        spec = self._child(node, "sensitivity_specification")
        if spec is not None:
            sens_list = self._child(spec, "sensitivity_list")
            if sens_list is not None:
                sensitivity = [vhdl_name(self._text(n)) for n in sens_list.children if n.is_named]
        proc = self._new_node(NodeKind.PROCESS, name, node, sensitivity=sensitivity)
        body = self._child(node, "sequential_block")
        if body is not None:
            variables = self._variables(node)
            values = ProcessValues(node, variables, self._nets, self._block_constants(body))
            self._process_dataflow(proc, body, sensitivity or [], variables, values)
        self._visit_in_scope(node, proc)

    def _variables(self, process: TSNode) -> set[str]:
        """What the declarative part of *process* declares: its variables."""
        out: set[str] = set()

        def walk(node: TSNode) -> None:
            for child in node.children:
                if child.type == "identifier_list":
                    out.update(map(vhdl_name, self._named_texts(child)))
                elif child.type not in ("sequential_block", "subprogram_definition"):
                    walk(child)

        walk(process)
        return out

    def _loop_parameters(self, site: TSNode) -> set[str]:
        """The parameters of the ``for`` loops around *site* in its process."""
        out: set[str] = set()
        parent = site.parent
        while parent is not None and parent.type != "process_statement":
            if parent.type == "loop_statement":
                loop = self._child(parent, "for_loop")
                spec = self._child(loop, "parameter_specification") if loop else None
                name = self._child(spec, "identifier") if spec else None
                if name is not None:
                    out.add(self._norm(name).strip())
            parent = parent.parent
        return out

    def _block_constants(self, site: TSNode) -> set[str]:
        """What the generate and ``block`` statements around *site* declare as constants;
        one may hide a generic of the entity."""
        out: set[str] = set()
        parent = site.parent
        while parent is not None and parent.type not in _SCOPE_STOP:
            for head in parent.children:
                for declared in self._children(head, "constant_declaration"):
                    names = self._child(declared, "identifier_list")
                    out.update(map(vhdl_name, self._named_texts(names)) if names else ())
            parent = parent.parent
        return out

    # -- dataflow (M5) ------------------------------------------------------------

    def _collect_names(self, node: TSNode, out: list[tuple[str, TSNode]]) -> None:
        """(root name, name node) pairs for every signal-shaped reference.

        A ``name`` whose first named child is an ``identifier`` is a
        reference. So may be one with the word of a standard library (``error``,
        ``read``): the design may declare a signal of that name, which only the
        linked design tells (#624, :meth:`_dataflow_ref`). A literal (``'0'``)
        is none; argument lists always are. An edge function is no reference,
        with or without its library before it.
        """
        arrow = self._child(node, "=>") if node.type == "element_association" else None
        if arrow is not None and node.parent is not None and node.parent.named_child_count > 1:
            # ``K => a``: only an aggregate of one element may have a net before the arrow.
            for child in node.children:
                if child.start_byte > arrow.start_byte:
                    self._collect_names(child, out)
            return
        if node.type == "name":
            first = next((c for c in node.children if c.is_named), None)
            if (
                first is not None
                and (first.type == "identifier" or is_library_name(first))
                and edge_function(node) is None
                and not self._is_of_type(node)
            ):
                out.append((net_root(node), node))
            for child in node.children:
                if child.is_named and child is not first:
                    self._collect_names(child, out)
            return
        for child in node.children:
            self._collect_names(child, out)

    def _is_of_type(self, name: TSNode) -> bool:
        """Whether *name* is ``v'length`` or another attribute that says something of the
        type of ``v`` and reads no value of it (#664)."""
        attribute = self._child(name, "attribute")
        text = self._text(attribute).lstrip("' \t\n").lower() if attribute is not None else ""
        return text in _TYPE_ATTRIBUTES

    def _edge_function_clocks(self, body: TSNode) -> list[tuple[str, str, TSNode]]:
        """(clock name, edge, site) for rising_edge/falling_edge calls."""
        clocks: list[tuple[str, str, TSNode]] = []

        def walk(n: TSNode) -> None:
            edge = edge_function(n) if n.type == "name" else None
            if edge is not None:
                args: list[tuple[str, TSNode]] = []
                self._collect_names(n, args)
                # ``rising_edge(to_x01(clk))``: the function is no clock.
                args.sort(key=lambda arg: self._of_library(arg[1]))
                if args:
                    clocks.append((args[0][0], edge, n))
            for child in n.children:
                walk(child)

        walk(body)
        return clocks

    def _of_library(self, name: TSNode) -> bool:
        """Whether the ``name`` node *name* starts with a library's word."""
        first = next((c for c in name.children if c.is_named), None)
        return first is not None and is_library_name(first)

    def _dataflow_ref(
        self,
        kind: EdgeKind,
        proc: Node,
        name: str,
        site: TSNode,
        confidence: float = CONFIDENCE_RESOLVED,
        **attrs: object,
    ) -> None:
        """A dataflow ref; one to a library's word counts only where the design
        declares a net of the name (``attrs["library_name"]``, #624)."""
        if site.type == "name" and self._of_library(site) and edge_function(site) is None:
            attrs["library_name"] = True
        self._ref(kind, proc.id, name, site, confidence, **attrs)

    def _targets(self, node: TSNode) -> list[TSNode]:
        """The ``name`` nodes the signal assignment *node* drives: the one
        before the ``<=``, in a selected assignment that after ``with ...
        select`` (#624), or those an aggregate lists."""
        holder = self._child(node, "select_target") or node
        operator = self._child(node, "signal_assignment")
        if operator is None:
            return []
        before = [c for c in holder.children if c.end_byte <= operator.start_byte]
        for child in reversed(before):
            if child.type == "name":
                return [child]
            if child.type == "aggregate":
                return self._aggregate_targets(child)
        return []

    def _target_root(self, target: TSNode) -> str:
        """The net the ``name`` node *target* is, or is a part of."""
        root = next((c for c in target.children if c.is_named), None)
        if root is None or not (root.type == "identifier" or is_library_name(root)):
            return ""
        return net_root(target)

    def _aggregate_targets(self, aggregate: TSNode) -> list[TSNode]:
        out: list[TSNode] = []
        for element in self._children(aggregate, "element_association"):
            # ``(0 => m, 1 => n)``: the target is the last child.
            value = next((c for c in reversed(element.children) if c.is_named), None)
            while value is not None and value.type not in ("name", "aggregate"):
                inner = [c for c in value.children if c.is_named]
                value = inner[0] if len(inner) == 1 else None
            if value is not None:
                out.extend([value] if value.type == "name" else self._aggregate_targets(value))
        return out

    def _process_dataflow(
        self,
        proc: Node,
        body: TSNode,
        sensitivity: list[str],
        variables: set[str],
        values: ProcessValues,
    ) -> None:
        targets: list[TSNode] = []
        released: list[TSNode] = []

        def find_assignments(n: TSNode) -> None:
            if n.type in _SEQUENTIAL_ASSIGNMENTS:
                targets.extend(self._targets(n))
            elif n.type == "simple_release_assignment":
                released.extend(self._targets(n))
            for child in n.children:
                find_assignments(child)

        find_assignments(body)
        target_ids = {t.id for t in (*targets, *released)}
        names: list[tuple[str, TSNode]] = []
        self._collect_names(body, names)
        # A variable, or the parameter of a loop, is no net (#664): its process reads what
        # it is made of. One with the name of a net may be that net, behind an alias.
        names = [
            (name, ref)
            for name, ref in names
            if name in self._nets
            or name not in variables
            and name not in self._loop_parameters(ref)
        ]

        emitted: set[tuple[EdgeKind, str]] = set()

        def emit(
            kind: EdgeKind,
            name: str,
            site: TSNode,
            confidence: float = CONFIDENCE_RESOLVED,
            **attrs: object,
        ) -> None:
            if not name or (kind, name) in emitted:
                return
            if name in variables and site.type == "name" and self._of_library(site):
                return
            emitted.add((kind, name))
            self._dataflow_ref(kind, proc, name, site, confidence, **attrs)

        for target in targets:
            if root := self._target_root(target):
                emit(EdgeKind.DRIVES, root, target, role="lhs")
        for name, site in names:
            if site.id in target_ids:
                continue
            emit(EdgeKind.READS, name, site, role="rhs")
        for name in sensitivity:
            emit(EdgeKind.READS, name, body, role="sensitivity")

        # Clocks: a tested edge is definitive; otherwise a unique clk-pattern
        # name in a short sensitivity list is a 0.4 heuristic.
        clocks: list[tuple[str, str | None, TSNode]] = [*self._edge_function_clocks(body)]
        tested, unclear = process_clocks(body, targets, self._nets - variables)
        clocks += tested
        clock_names = set()
        self._clock_parts(proc, body, ((name, self._clock_text(site)) for name, _e, site in clocks))
        for name, edge, site in clocks:
            if name not in clock_names:
                clock_names.add(name)
                emit(EdgeKind.CLOCKED_BY, name, site, evidence="edge_function", edge=edge)
        if not clocks and len(sensitivity) <= 2:
            candidates = [n for n in sensitivity if _CLOCK_NAME_RE.search(n)]
            if len(candidates) == 1:
                clock_names.add(candidates[0])
                emit(
                    EdgeKind.CLOCKED_BY,
                    candidates[0],
                    body,
                    confidence=CONFIDENCE_HEURISTIC,
                    evidence="name",
                )
        roots = [(self._target_root(target), target) for target in targets]
        reads_ = [(name, ref) for name, ref in names if ref.id not in target_ids]
        self._data_parts(proc, body, reads_, roots, values)
        if not released and not (clock_names and not clocks) and len(clock_names) < 2:
            self._transfer_facts(proc, body, "".join(clock_names), variables)
            if not clock_names and not unclear and "assigns" in proc.attrs:
                self._copied_parts(proc, body, variables, values)
        if targets and unclear and not clock_names:
            proc.attrs["unclear_clock"] = sorted(unclear)
        reads = {name for kind, name in emitted if kind is EdgeKind.READS}
        for name in sorted(reads | set(sensitivity)):
            if RESET_NAME_RE.search(name) and name not in clock_names:
                emit(
                    EdgeKind.RESETS,
                    name,
                    body,
                    confidence=CONFIDENCE_HEURISTIC,
                    evidence="name",
                )

    def _transfer_facts(
        self,
        proc: Node,
        site: TSNode,
        clock: str,
        variables: set[str],
        register: ClockedAssignment | None = None,
    ) -> None:
        """``attrs["assigns"]``, ``["cond_reads"]`` and ``["elements"]`` of the statements
        *site* of a process or of a concurrent assignment, as the SystemVerilog parser records
        them (:mod:`.vhdl_process`, #796). *register*: what is known of the assignment, a
        shift register that waits for a clock."""

        reader = self._reader(clock, variables)
        if site.type != "sequential_block":
            facts = read_assignment(site, reader)
        else:
            facts = read_process(site.parent, site, reader) if site.parent is not None else None
        if facts is None:
            return
        conds = facts.cond_reads if register is None else register.cond_reads
        used = {str(name) for fact in facts.assigns for name in (fact[0], *fact[2], *fact[3])}
        used.update(conds)
        if len(set(map(plain_name, used))) < len(used):
            return  # ``s`` and ``work.pk.s``: the facts would not say which one
        proc.attrs["assigns"] = [
            [plain_name(to), op, plain_names(data), plain_names(index)]
            for to, op, data, index in facts.assigns
        ]
        proc.attrs["cond_reads"] = plain_names(conds)
        self._loop_index_facts(proc, site, variables)
        parts = (proc.attrs.get("parts") or {}).get("r") or {}
        if parts:
            parts = {plain_name(name): held for name, held in parts.items()}
            proc.attrs["parts"] = {**proc.attrs["parts"], "r": parts}
        hidden = {*variables, *((proc.attrs.get("loops") or {}).get("vars") or ())}
        if elements := constant_elements(parts, self._nets, hidden):
            proc.attrs["elements"] = elements

    def _loop_index_facts(self, proc: Node, site: TSNode, variables: set[str]) -> None:
        """The parameters of the generate loops around *site* in the indexes of the
        ``assigns`` of *proc*. They select one fixed part per iteration if each net that is
        taken is another part, or another net, in each: then they are left out (#749). Else
        ``attrs["loop_parts"]`` has what tells pass 2 whether they do, as the SystemVerilog
        parser records it (#773, #813)."""
        assigns: list[list[Any]] = proc.attrs["assigns"]
        names, _conds = self._loop_conds(site)
        genvars = set(names or ()) - variables - {""}
        if not names or len(genvars) < len(names) or self._hides(site, genvars):
            return
        if genvars.isdisjoint(name for fact in assigns for name in fact[3]):
            return
        parts = proc.attrs.get("parts") or {}
        data = {str(name): parts.get("r", {}).get(name, [""]) for f in assigns for name in f[2]}
        made = {str(fact[0]): parts.get("w", {}).get(fact[0], [""]) for fact in assigns}
        held = {name: sorted({*data.get(name, ()), *made.get(name, ())}) for name in data | made}
        loops = self._loop_facts(site, held)
        if loops is None:
            return
        own = loops.get("nets") or {}

        def is_fixed(fact: list[Any]) -> bool:
            return all(
                own.get(name) == len(names)
                or all(
                    genvars.issubset(vhdl_identifiers(text))
                    and (text in made[fact[0]] or _STEP_SELECT_RE.fullmatch(text))
                    for text in data[name]
                )
                for name in fact[2]
            )

        for fact in filter(is_fixed, assigns):
            fact[3] = [name for name in fact[3] if name not in genvars]
        if genvars.isdisjoint(name for fact in assigns for name in fact[3]):
            return
        bounds = {
            w
            for spec in loops["exprs"] or ()
            for text in spec or ()
            for w in vhdl_identifiers(text)
        }
        if bounds.isdisjoint(self._block_constants(site)):
            proc.attrs["loop_parts"] = {"nets": dict(sorted(held.items())), "loops": loops}

    def _hides(self, site: TSNode, names: Collection[str]) -> bool:
        """Whether a loop in the statements *site* has a parameter with one of *names*."""
        if site.type == "parameter_specification":
            name = self._child(site, "identifier")
            return name is not None and self._norm(name).strip() in names
        return any(self._hides(child, names) for child in site.children)

    def _reader(self, clock: str = "", variables: Collection[str] = ()) -> Reader:
        def names(node: TSNode) -> list[tuple[str, TSNode]]:
            out: list[tuple[str, TSNode]] = []
            self._collect_names(node, out)
            return out

        return Reader(
            names=names,
            targets=self._targets,
            root=self._target_root,
            select=self._select_text,
            branches=self._branches,
            type_of=self._type_of,
            variables=variables,
            nets=self._nets,
            clock=clock,
        )

    def _actual_facts(self, expr: TSNode, genvars: set[str]) -> dict[str, Any] | None:
        """What the actual *expr* of a port map makes of the names in it, as an assignment
        in front of the instance would (#803). Pass 2 knows which of them are nets."""
        reader = self._reader()
        names = reader.names(expr)
        if not names or re.fullmatch(r"\w+", self._text(expr).strip()):
            return None
        op, data, index = read_expression(expr, reader)
        hidden = sorted(self._block_constants(expr))
        facts: dict[str, Any] = {"op": op, "data": data, "index": index, "hidden": hidden}
        parts: dict[str, set[str]] = {}
        for name, ref in names:
            if name in data:
                parts.setdefault(name, set()).add(vhdl_select(self._select_text(ref, name)))
        known = {
            name: sorted(held)
            for name, held in sorted(parts.items())
            if "" not in held
            and genvars.isdisjoint(w for text in held for w in re.findall(r"\w+", text))
        }
        if known:
            facts["parts"] = {"r": known}
            if elements := constant_elements(known, data, genvars):
                facts["elements"] = elements
        return facts

    def _copied_parts(
        self, proc: Node, body: TSNode, variables: set[str], values: ProcessValues
    ) -> None:
        """Which part goes with which in the combinational process *proc*, as the
        SystemVerilog parser records it: ``attrs["parts"]["a"]`` with ``["inner_loops"]``
        (#797), and ``["copies"]`` if it has no condition (#664)."""
        found: list[TSNode] = []

        def find(node: TSNode) -> None:
            for child in node.children:
                if child.type in _SEQUENTIAL_ASSIGNMENTS:
                    found.append(child)
                else:
                    find(child)

        find(body)
        made = self._made_of(body, variables, values)
        constants = self._block_constants(body)
        entries: list[list[Any]] = []
        copies: list[list[str]] = []
        loops: dict[str, list[str]] = {}
        plain = not proc.attrs["cond_reads"]
        for node in found:
            targets = self._targets(node)
            names: list[tuple[str, TSNode]] = []
            self._collect_names(node, names)
            ids = {target.id for target in targets}
            sources = [(name, ref) for name, ref in names if ref.id not in ids]
            local = [n for n, ref in names if n in variables or n in self._loop_parameters(ref)]
            through = {n for n, ref in sources if n in variables and not values.is_known(ref, n)}
            sources = [(n, ref) for n, ref in sources if n not in local]
            roots = [self._target_root(target) for target in targets]
            taken = {*(name for name, _ref in sources), *(n for v in through for n in made[v])}
            if any("." in name for name in (*roots, *taken)):
                return
            selects = [
                (ref, vhdl_select(self._select_text(ref, name)))
                for name, ref in [*zip(roots, targets, strict=True), *sources]
            ]
            for texts in values.together(selects, loops):
                reads: dict[str, set[str]] = {}
                for variable in through:
                    for name, held in made[variable].items():
                        reads.setdefault(name, set()).update(held)
                for (name, _ref), text in zip(sources, texts[len(targets) :], strict=True):
                    reads.setdefault(name, set()).add(text)
                parts = {name: sorted(held) for name, held in sorted(reads.items())}
                for root, text in zip(roots, texts, strict=False):
                    entries.append([root, [text], parts])
            target = self._child(node, "name", "aggregate")
            value = self._branches(node)
            words = {word for _ref, text in selects for word in vhdl_identifiers(text)}
            if target is None or len(value) != 1 or local or not constants.isdisjoint(words):
                plain = False
            elif pairs := copies_of(target, value[0][0], self._type_of):
                copies += map(list, pairs)
            else:
                plain = False
        wide = [entry for entry in entries if entry[1] != [""]]
        if wide and len(entries) > 1:
            proc.attrs.setdefault("parts", {})["a"] = entries
            if loops:
                proc.attrs["inner_loops"] = loops
        if plain and any(is_part_copy(left, right) for left, right in copies):
            proc.attrs["copies"] = copies

    def _made_of(
        self, body: TSNode, variables: set[str], values: ProcessValues
    ) -> dict[str, dict[str, set[str]]]:
        """What each of the *variables* takes anywhere in *body*: net -> its selects."""
        made: dict[str, dict[str, set[str]]] = {name: {} for name in variables}
        by: dict[str, set[str]] = {name: set() for name in variables}

        def find(node: TSNode) -> None:
            for child in node.children:
                if not child.type.endswith("variable_assignment"):
                    find(child)
                    continue
                names: list[tuple[str, TSNode]] = []
                self._collect_names(child, names)
                for target in {name for name, _ref in names} & variables:
                    for name, ref in names:
                        if name in variables:
                            by[target].add(name)
                        elif name not in self._loop_parameters(ref):
                            select = vhdl_select(self._select_text(ref, name))
                            made[target].setdefault(name, set()).update(values.selects(ref, select))

        find(body)
        for _ in variables:
            for target, others in by.items():
                for other in others - {target}:
                    for name, held in made[other].items():
                        made[target].setdefault(name, set()).update(held)
        return made

    def _select_text(self, ref: TSNode, name: str) -> str:
        """What the ``name`` node *ref* has behind the *name* of its net, without an
        attribute: ``(3 downto 2)`` of ``v(3 downto 2)``."""
        steps = [c for c in ref.children if c.is_named and c.type != "attribute"]
        taken = 3 if name.startswith("work.") else 1
        return " ".join(self._text(step) for step in steps[taken:])

    def _clock_text(self, site: TSNode) -> str:
        """The net on whose edge the clock *site* waits, as it is written: ``ck(0)``
        of ``rising_edge(ck(0))`` and of ``ck(0)'event`` (#661)."""
        if edge_function(site) is not None:
            args: list[tuple[str, TSNode]] = []
            self._collect_names(site, args)
            args.sort(key=lambda arg: self._of_library(arg[1]))
            site = args[0][1]
        return net_text(site)

    def _clock_parts(self, proc: Node, site: TSNode, terms: Iterable[tuple[str, str]]) -> None:
        """``attrs["parts"]["c"]`` and ``attrs["loops"]`` of the process *proc*, as the
        SystemVerilog parser records them (#661). *terms*: the clocks and how each
        is written; an index reads ``[0]``. ``["r"]`` has the parts that *site* names of a
        vector of which it is clocked by a bit (#688), those in its clock too."""
        found: dict[str, set[str]] = {}
        for name, text in terms:
            found.setdefault(name, set()).add(vhdl_select(text[len(name) :]))
        loops = self._loop_facts(site, found)
        if not loops and not any(any(texts) for texts in found.values()):
            return
        proc.attrs["parts"] = {"c": {name: sorted(held) for name, held in sorted(found.items())}}
        names: list[tuple[str, TSNode]] = []
        self._collect_names(site, names)
        reads: dict[str, set[str]] = {name: set() for name in found if any(found[name])}
        for name, ref in names:
            if name in reads:
                reads[name].add(vhdl_select(self._select_text(ref, name)))
        if reads:
            proc.attrs["parts"]["r"] = {name: sorted(held) for name, held in sorted(reads.items())}
        if loops:
            proc.attrs["loops"] = loops

    def _data_parts(
        self,
        proc: Node,
        site: TSNode,
        reads: Iterable[tuple[str, TSNode]],
        writes: Iterable[tuple[str, TSNode]],
        values: ProcessValues | None = None,
    ) -> None:
        """``attrs["parts"]`` with the parts of nets that the process *proc* reads (``r``)
        and writes (``w``), as the SystemVerilog parser records them (#664): ``v(0)`` and
        ``r.a`` for the nets that it never names whole. A select that names a variable of
        the process, or the parameter of a loop, is read with the *values* that it has.
        With the ``attrs["loops"]`` that the selects need."""
        parts = proc.attrs.get("parts") or {}
        every: dict[str, set[str]] = {}
        for key, names in (("r", reads), ("w", writes)):
            found: dict[str, set[str]] = {}
            for name, ref in names:
                select = vhdl_select(self._select_text(ref, name))
                words = set(map(vhdl_name, vhdl_identifiers(select)))
                if words and values is not None:
                    found.setdefault(name, set()).update(values.selects(ref, select))
                    continue
                if words and not words.isdisjoint(self._block_constants(ref)):
                    select = ""
                found.setdefault(name, set()).add(select)
            known = {n: sorted(texts) for n, texts in sorted(found.items()) if "" not in texts}
            if known:
                parts[key] = {**known, **parts.get(key, {})}
                for name, texts in known.items():
                    every.setdefault(name, set()).update(texts)
        if not every:
            return
        proc.attrs["parts"] = parts
        if loops := self._loop_facts(site, every):
            held = proc.attrs.get("loops") or {}
            nets = {**loops.get("nets", {}), **held.get("nets", {})}
            proc.attrs["loops"] = {**loops, **({"nets": nets} if nets else {})}

    def _loop_facts(self, site: TSNode, nets: Mapping[str, Iterable[str]]) -> dict[str, Any] | None:
        """The ``for ... generate`` loops around *site*, as the SystemVerilog parser's
        ``_loop_facts``, when a select of *nets* names the parameter of one, or one
        declares a net of them."""
        names, conds = self._loop_conds(site)
        generate = self._generate_scopes(site)
        if not names or not generate:
            return None
        inside = {
            net: sum(scope.endswith("[]") for scope in generate[:depth])
            for net, depth in (self._loop_nets(site, generate) or {}).items()
            if net in nets
        }
        words = {word for texts in nets.values() for t in texts for word in vhdl_identifiers(t)}
        if not inside and words.isdisjoint(names):
            return None
        out: dict[str, Any] = {
            "vars": names,
            "ranges": self._loop_ranges(site),
            "exprs": self._loop_exprs(site),
        }
        if conds:
            out["conds"] = conds
        if inside:
            out["nets"] = inside
        return out

    def _on_concurrent_assignment(self, node: TSNode) -> None:
        proc = self._new_node(
            NodeKind.PROCESS,
            f"assign@{node.start_point[0] + 1}",
            node,
            style="concurrent_assignment",
        )
        targets = self._targets(node)
        target_ids = {target.id for target in targets}
        driven = [(root, target) for target in targets if (root := self._target_root(target))]
        for root, target in dict(driven).items():
            self._dataflow_ref(EdgeKind.DRIVES, proc, root, target, role="lhs")
        names: list[tuple[str, TSNode]] = []
        self._collect_names(node, names)
        guard = self._guard(node)
        one = driven[0][0] if len(driven) == 1 else ""
        register = read_register(self._branches(node), guard, one, self._nets)
        if register is not None and self._child(node, "select_target") is not None:
            register.assigns = None  # its values and the selector are not read (#624)
        if register is not None and guard is not None:
            self._collect_names(guard, names)
        seen: set[str] = set()
        for name, site in names:
            if site.id in target_ids:
                continue
            if register is not None and site.id in register.clock_sites:
                continue
            if name not in seen:
                seen.add(name)
                self._dataflow_ref(EdgeKind.READS, proc, name, site, role="rhs")
        if register is not None:
            self._register_refs(proc, register, seen, node)
        sites = register.clock_sites if register is not None else ()
        reads = [(n, ref) for n, ref in names if ref.id not in target_ids and ref.id not in sites]
        if register is None and targets and guard is None:
            self._part_copy(proc, node, targets)
        self._data_parts(proc, node, reads, driven)
        if targets and (guard is None if register is None else register.shifts):
            self._transfer_facts(proc, node, "", set(), register)

    def _part_copy(self, proc: Node, node: TSNode, targets: list[TSNode]) -> None:
        """``attrs["part_copies"]`` of a concurrent assignment that copies or gates
        nets or parts of them, as the SystemVerilog parser records them (#661);
        whole nets, too. An aggregate by the fields of a record is in ``attrs["copies"]``,
        with a value that is not read as ``?`` (#664)."""
        branches = self._branches(node)
        if len(branches) != 1 or branches[0][1] is not None:
            return
        target = self._child(node, "name", "aggregate")
        pairs = copies_of(target, branches[0][0], self._type_of) if target is not None else []
        found: dict[str, list[str]] = {}
        for text in (text for pair in pairs for text in pair):
            for name, select in nets_in(read_net_expr(text)):
                found.setdefault(name, []).append(select)
        if not any(nets_in(read_net_expr(right)) for _left, right in pairs):
            return
        words = {word for held in found.values() for s in held for word in vhdl_identifiers(s)}
        if not words.isdisjoint(self._block_constants(node)):
            return
        fields = len(pairs) > 1 or pairs[0][1] == UNREAD
        proc.attrs["copies" if fields else "part_copies"] = [list(pair) for pair in pairs]
        if self._in_conditional_generate(node):
            proc.attrs["cond_generate"] = True
        if loops := self._loop_facts(node, found):
            proc.attrs["loops"] = loops

    def _type_of(self, net: str) -> str:
        """The type of the net *net* of the architecture, ``""`` when that is not known or
        a block has another net of the name."""
        first, entity = self._architecture
        held = {
            str(n.attrs.get("type_text") or "")
            for at, n in enumerate(self.ir.nodes)
            if n.name == net
            and (n.kind is NodeKind.SIGNAL and at >= first)
            or (n.kind is NodeKind.PORT and n.qualified_name == f"{entity}.{net}")
        }
        return next(iter(held)) if len(held) == 1 else ""

    def _in_conditional_generate(self, node: TSNode) -> bool:
        parent = node.parent
        while parent is not None and parent.type not in _SCOPE_STOP:
            if parent.type in ("if_generate", "case_generate_statement"):
                return True
            parent = parent.parent
        return False

    def _guard(self, node: TSNode) -> TSNode | None:
        """The condition a ``guarded`` assignment waits for: that of the
        innermost block that has one."""
        block = node.parent if self._child(node, "guarded") is not None else None
        while block is not None:
            guard = self._child(block, "guard_condition")
            if guard is not None:
                return guard
            block = block.parent
        return None

    def _branches(self, node: TSNode) -> list[tuple[TSNode, TSNode | None]]:
        """``(value, condition)`` of each waveform of an assignment, in order;
        the condition of the last one may be missing."""
        branches: list[tuple[TSNode, TSNode | None]] = []
        for child in (self._child(node, "conditional_waveforms") or node).children:
            if child.type == "when_expression" and branches:
                branches[-1] = (branches[-1][0], child)
            value = self._child(child, "waveform") if child.type == "else_waveform" else child
            if value is not None and value.type == "waveform":
                branches.append((value, None))
        return branches

    def _register_refs(
        self, proc: Node, register: ClockedAssignment, reads: set[str], node: TSNode
    ) -> None:
        """The facts and the CLOCKED_BY / RESETS refs of a clocked assignment (#519)."""
        texts = [(name, text) for name in register.clocks for text in register.terms[name]]
        self._clock_parts(proc, node, texts)
        if register.assigns is not None:
            proc.attrs["assigns"] = register.assigns
            proc.attrs["cond_reads"] = register.cond_reads
        for name, edge in register.clocks.items():
            self._ref(EdgeKind.CLOCKED_BY, proc.id, name, node, evidence="edge_function", edge=edge)
        for name in register.resets:
            self._ref(EdgeKind.RESETS, proc.id, name, node, evidence="reset_test", is_async=True)
        for name in sorted(reads - set(register.resets) - register.clocks.keys()):
            if RESET_NAME_RE.search(name):
                self._ref(
                    EdgeKind.RESETS,
                    proc.id,
                    name,
                    node,
                    confidence=CONFIDENCE_HEURISTIC,
                    evidence="name",
                    is_async=name in register.async_tests,
                )

    def _on_subprogram(self, node: TSNode) -> None:
        spec = self._child(node, "function_specification", "procedure_specification")
        if spec is None:
            return
        name = self._unit_name(spec)
        if not name:
            return
        kind = NodeKind.FUNCTION if spec.type == "function_specification" else NodeKind.TASK
        self._new_node(kind, name, node)

    # -- instantiations ------------------------------------------------------------

    def _on_instantiation(self, node: TSNode) -> None:
        label_decl = self._child(node, "label_declaration")
        label = self._child(label_decl, "label") if label_decl is not None else None
        if label is None:
            return
        style, target, library, architecture = self._instantiated_unit(node)
        if not target:
            return
        loop_vars, loop_conds = self._loop_conds(node)
        generate = self._generate_scopes(node)
        inst = self._new_node(
            NodeKind.INSTANCE,
            self._text(label),
            node,
            target=target,
            style=style,
            library=library,
            architecture=architecture,
            generate=generate,
            arms=self._generate_arms(node),
            component_package=self._component_package(node) if style == "component" else None,
            loop_ranges=self._loop_ranges(node),
            loop_exprs=self._loop_exprs(node),
            loop_vars=loop_vars,
            loop_conds=loop_conds,
            param_overrides=self._generic_overrides(node),
            loop_nets=self._loop_nets(node, generate),
        )
        self._ref(
            EdgeKind.INSTANTIATES,
            inst.id,
            target,
            node,
            style=style,
            library=library,
            architecture=architecture,
        )
        self._collect_map(node, "generic_map_aspect", EdgeKind.PARAMETERIZES, inst, target)
        self._collect_map(node, "port_map_aspect", EdgeKind.CONNECTS, inst, target)

    def _generic_overrides(self, node: TSNode) -> list[list[str | None]] | None:
        """Generic map overrides ``[[formal_or_None, expr_text], ...]`` on a
        VHDL instantiation (#370), or ``None`` when there is no generic map."""
        aspect = self._child(node, "generic_map_aspect")
        assoc_list = self._child(aspect, "association_list") if aspect is not None else None
        if assoc_list is None:
            return None
        out: list[list[str | None]] = []
        for elem in self._children(assoc_list, "association_element"):
            formal = self._child(elem, "name")
            expr = self._child(elem, "conditional_expression")
            if expr is None and formal is not None:
                continue
            fname = self._norm(formal).strip() if formal is not None else None
            # An ``open`` by position keeps the place of those after it (#697).
            out.append([fname, self._text(expr).strip() if expr is not None else "open"])
        return out or None

    def _add_scope(self, node: TSNode, attrs: dict[str, object]) -> None:
        """Say in *attrs* in which generate statements and blocks of its
        architecture *node* is (#476), as the SV parser does: ``generate``, and
        ``blocks``, a number each. The arms of an ``if`` or ``case`` generate
        share its label, and each has its own number."""
        blocks = self._block_numbers_of(node)
        if blocks:
            attrs.setdefault("generate", self._generate_scopes(node))
            attrs["blocks"] = blocks

    def _block_numbers_of(self, node: TSNode) -> list[int]:
        """The number of each generate statement and block around *node* in its
        architecture, outermost first."""
        blocks: list[tuple[int, int]] = []
        arm: TSNode | None = None
        parent = node.parent
        while parent is not None and parent.type not in _SCOPE_STOP:
            if parent.type in _GENERATE_BODIES:
                arm = arm or parent
            elif parent.type in _SCOPE_STATEMENTS:
                block = arm or parent
                blocks.append((block.start_byte, block.end_byte))
                arm = None
            parent = parent.parent
        if not blocks:
            return []
        numbers = self._block_numbers[parent.start_byte if parent is not None else -1]
        return [numbers.setdefault(b, len(numbers) + 1) for b in reversed(blocks)]

    def _generate_arms(self, node: TSNode) -> list[str | None] | None:
        """The alternative label of the ``if`` / ``case`` generate arm around the
        instantiation *node*, one per step of its ``generate`` attr (the
        INSTANCE ``arms`` attr, #686): ``for g(alt)`` of a configuration names
        an arm by it. ``None`` when no arm has a label."""
        out: list[str | None] = []
        arm: str | None = None
        inside = False
        parent = node.parent
        while parent is not None and parent.type not in _SCOPE_STOP:
            if parent.type in _GENERATE_ARMS and not inside:
                inside = True  # an ``elsif`` arm is a child of the ``if`` arm
                decl = self._child(parent, "label_declaration")
                label = self._child(decl, "label") if decl is not None else None
                arm = self._norm(label) if label is not None else None
            elif parent.type in _SCOPE_STATEMENTS and self._child(parent, "label_declaration"):
                out.append(arm)
                arm, inside = None, False
            parent = parent.parent
        return out[::-1] if any(out) else None

    def _generate_scopes(self, node: TSNode) -> list[str] | None:
        """The labelled statements enclosing the instantiation *node* in its
        architecture, outermost first (the INSTANCE ``generate`` attr, #352,
        in the shape the SV parser records, #343): each generate statement's
        or block's label, lowercased, with ``[]`` appended for a ``for ...
        generate``, so an SDC cell path (``gen_blk[0]/u_sync``) can be checked
        against it in pass 2. An ``if`` / ``case`` generate is named by its
        statement label; the VHDL-2008 alternative labels are not path
        steps. ``None`` outside any such statement."""
        out: list[str] = []
        parent = node.parent
        while parent is not None and parent.type not in _SCOPE_STOP:
            if parent.type in _SCOPE_STATEMENTS:
                decl = self._child(parent, "label_declaration")
                label = self._child(decl, "label") if decl is not None else None
                if label is not None:
                    loop = "[]" if parent.type == _LOOP_GENERATE else ""
                    out.append(self._norm(label).strip() + loop)
            parent = parent.parent
        return out[::-1] or None

    def _loop_nets(self, node: TSNode, generate: list[str] | None) -> dict[str, int] | None:
        """The signals in the instantiation *node*'s maps that a generate
        statement or block declares inside a ``for ... generate`` (the
        INSTANCE ``loop_nets`` attr, #416), as the SV parser records them."""
        if not generate or not any(scope.endswith("[]") for scope in generate):
            return None
        declared: list[frozenset[str]] = []  # per scope, innermost first
        parent = node.parent
        while parent is not None and parent.type not in _SCOPE_STOP:
            if parent.type in _SCOPE_STATEMENTS and self._child(parent, "label_declaration"):
                names: set[str] = set()
                stack = [c for c in parent.children if c.is_named]
                while stack:
                    cur = stack.pop()
                    if cur.type == "signal_declaration":
                        held = self._child(cur, "identifier_list")
                        if held is not None:
                            names.update(vhdl_name(n) for n in self._named_texts(held))
                    elif cur.type not in _SCOPE_STATEMENTS:
                        stack.extend(c for c in cur.children if c.is_named)
                declared.append(frozenset(names))
            parent = parent.parent
        text = vhdl_name(self._text(node))
        # An extended identifier is one name, no word inside it is (#436).
        words = vhdl_identifiers(text) if "\\" in text else None
        return loop_nets(generate, declared[::-1], text, words)

    def _loop_ranges(self, node: TSNode) -> list[list[int] | None] | None:
        """The index range ``[low, high]`` of each ``for ... generate``
        enclosing the instantiation *node* in its architecture, outermost
        first, one per ``[]`` scope of its ``generate`` attr (the INSTANCE
        ``loop_ranges`` attr, #349): ``None`` for a loop whose bounds are
        not integer literals (``0 to N - 1``) or that runs no iteration.
        ``None`` when no loop's bounds are known."""
        out: list[list[int] | None] = []
        parent = node.parent
        while parent is not None and parent.type not in _SCOPE_STOP:
            if parent.type == _LOOP_GENERATE and self._child(parent, "label_declaration"):
                m = _LOOP_RANGE_RE.match(self._text(parent))
                lo, hi = (int(m.group(1)), int(m.group(3))) if m else (0, -1)
                if m and m.group(2).lower() == "downto":
                    lo, hi = hi, lo
                out.append([lo, hi] if lo <= hi else None)
            parent = parent.parent
        return out[::-1] if any(out) else None

    def _loop_exprs(self, node: TSNode) -> list[list[str] | None] | None:
        """Symbolic bound specs ``[a_expr, op, b_expr, dir]`` for enclosing
        VHDL ``for ... generate`` loops whose bounds are not plain integer
        literals (#370), outermost first, parallel to ``loop_ranges``."""
        out: list[list[str] | None] = []
        parent = node.parent
        while parent is not None and parent.type not in _SCOPE_STOP:
            if parent.type == _LOOP_GENERATE and self._child(parent, "label_declaration"):
                text = self._text(parent)
                if _LOOP_RANGE_RE.match(text):
                    out.append(None)
                elif m := _LOOP_EXPR_RE.match(text):
                    down = m.group(2).lower() == "downto"
                    out.append(
                        [
                            m.group(1).strip(),
                            ">=" if down else "<=",
                            m.group(3).strip(),
                            "-" if down else "+",
                        ]
                    )
                else:
                    out.append(None)
            parent = parent.parent
        return out[::-1] if any(out) else None

    def _vhdl_choice_cond(self, sel_text: str, alt: TSNode) -> str | None:
        """Boolean condition for a VHDL ``case ... generate`` alternative."""
        choices = self._child(alt, "choices")
        items = (
            [c for c in choices.children if c.is_named]
            if choices is not None
            else [
                c
                for c in alt.children
                if c.is_named
                and c.type not in ("case_generate_body", "OTHERS", "label_declaration")
            ]
        )
        if not items:
            return None
        parts: list[str] = []
        for ch in items:
            if ch.type == "simple_range":
                m = re.fullmatch(
                    r"(.+?)\s+(to|downto)\s+(.+)",
                    self._text(ch).strip(),
                    re.IGNORECASE | re.DOTALL,
                )
                if m:
                    a, b = m.group(1).strip(), m.group(3).strip()
                    lo, hi = (b, a) if m.group(2).lower() == "downto" else (a, b)
                    parts.append(f"(({sel_text}) >= ({lo}) and ({sel_text}) <= ({hi}))")
                    continue
            parts.append(f"(({sel_text}) = ({self._text(ch).strip()}))")
        return " or ".join(parts) if parts else None

    def _loop_vars(self, node: TSNode) -> set[str]:
        """The parameters of the ``for ... generate`` loops around *node* (#574)."""
        out: set[str] = set()
        parent = node.parent
        while parent is not None and parent.type not in _SCOPE_STOP:
            if parent.type == _LOOP_GENERATE:
                loop = self._child(parent, "for_loop")
                spec = self._child(loop, "parameter_specification") if loop else None
                name = self._child(spec, "identifier") if spec else None
                if name is not None:
                    out.add(self._norm(name).strip())
            parent = parent.parent
        return out

    def _loop_conds(self, node: TSNode) -> tuple[list[str] | None, list[str] | None]:
        """Loop variables and enclosing ``if``/``case``-generate condition
        expressions for a VHDL instantiation inside at least one ``for``-generate
        loop (#371), outermost first. Both are ``None`` outside a loop, the
        conditions outside a conditional generate, too."""
        loop_vars: list[str] = []
        conds: list[str] = []
        child = node
        parent = node.parent
        while parent is not None and parent.type not in _SCOPE_STOP:
            if parent.type == _LOOP_GENERATE and self._child(parent, "label_declaration"):
                fl = self._child(parent, "for_loop")
                ps = self._child(fl, "parameter_specification") if fl is not None else None
                ident = self._child(ps, "identifier") if ps is not None else None
                loop_vars.append(self._norm(ident).strip() if ident is not None else "")
            elif parent.type in ("if_generate", "elsif_generate"):
                body = self._child(parent, "generate_body")
                cond = next(
                    (
                        c
                        for c in parent.children
                        if c.is_named
                        and c.type not in ("generate_body", "elsif_generate", "else_generate")
                    ),
                    None,
                )
                if cond is not None:
                    ctext = self._text(cond).strip()
                    if body is not None and child == body:
                        conds.append(f"({ctext})")
                    else:
                        conds.append(f"not ({ctext})")
            elif parent.type == "case_generate_alternative":
                blk = parent.parent
                stmt = blk.parent if blk is not None else None
                if stmt is not None and stmt.type == "case_generate_statement":
                    sel = next(
                        (
                            c
                            for c in stmt.children
                            if c.is_named
                            and c.type
                            not in ("label_declaration", "case_generate_block", "end_generate")
                        ),
                        None,
                    )
                    if sel is not None:
                        stext = self._text(sel).strip()
                        alt_cond = self._vhdl_choice_cond(stext, parent)
                        if alt_cond is not None:
                            conds.append(alt_cond)
                        elif self._child(parent, "OTHERS") is not None and blk is not None:
                            other_parts = [
                                c
                                for sib in self._children(blk, "case_generate_alternative")
                                if sib != parent
                                and (c := self._vhdl_choice_cond(stext, sib)) is not None
                            ]
                            if other_parts:
                                conds.append(f"not ({' or '.join(other_parts)})")
            child = parent
            parent = parent.parent
        return loop_vars[::-1] or None, conds[::-1] if loop_vars and conds else None

    def _instantiated_unit(self, node: TSNode) -> tuple[str, str, str | None, str | None]:
        """Classify an instantiation: (style, target, library, architecture)."""
        unit = self._child(node, "instantiated_unit")
        if unit is None:
            # Bare component name: ``u1 : fifo``.
            name = self._child(node, "name")
            return ("component", self._component_name(name), None, None)
        if self._child(unit, "component") is not None:  # ``u1 : component fifo``
            return ("component", self._component_name(self._child(unit, "name")), None, None)
        style = "configuration" if self._child(unit, "configuration") is not None else "entity"
        return (style, *self._parse_unit_name(unit))

    def _component_package(self, node: TSNode) -> list[str | None] | None:
        """``[library, package]`` of ``u : work.pk.c`` (#696); ``None`` for a bare name."""
        name = self._child(self._child(node, "instantiated_unit") or node, "name")
        before = _SELECTED_RE.fullmatch(self._norm(name)) if name is not None else None
        if before is None:
            return None
        package = _SELECTED_RE.fullmatch(before[1])
        return [package[1], package[2]] if package else [None, before[1]]

    def _component_name(self, name: TSNode | None) -> str:
        """The simple name of the component *name*, ``c`` for ``work.pkg.c``."""
        return self._last_name(self._norm(name)) if name is not None else ""

    @staticmethod
    def _last_name(name: str) -> str:
        return m.group(2) if (m := _SELECTED_RE.fullmatch(name)) else name

    def _parse_unit_name(self, unit: TSNode) -> tuple[str, str | None, str | None]:
        """(target, library, architecture) from an instantiated_unit /
        entity_aspect — the grammar shapes ``work.alu(rtl)`` two ways."""
        library = None
        lib_ns = self._child(unit, "library_namespace")
        if lib_ns is not None:
            library = self._norm(lib_ns)
        name = self._child(unit, "name")
        target = self._norm(name) if name is not None else ""
        if m := _SELECTED_RE.fullmatch(target):
            library, target = m.groups()
        # A trailing identifier outside the name is the architecture:
        # ``entity work.alu(rtl)``.
        architecture = None
        if name is not None:
            siblings = [c for c in unit.children if c.is_named and c.start_byte > name.end_byte]
            if siblings:
                architecture = self._norm(siblings[0])
        return (target, library, architecture)

    def _collect_map(
        self, node: TSNode, aspect_type: str, kind: EdgeKind, inst: Node, target: str
    ) -> None:
        aspect = self._child(node, aspect_type)
        assoc_list = self._child(aspect, "association_list") if aspect is not None else None
        if assoc_list is None:
            return
        name_key = "port_name" if kind is EdgeKind.CONNECTS else "param_name"
        value_key = "expr_text" if kind is EdgeKind.CONNECTS else "value_text"
        position = 0
        genvars = self._loop_vars(node) if kind is EdgeKind.CONNECTS else set()
        pieces: dict[str, list[list[str]]] = {}
        found: list[tuple[TSNode, dict[str, Any]]] = []
        for element in self._children(assoc_list, "association_element"):
            # Named ``formal => actual`` has a direct ``name`` child for the
            # formal; a positional actual's expression is the only child.
            formal = self._child(element, "name")
            expr = self._child(element, "conditional_expression", "open")
            attrs: dict[str, Any] = {value_key: self._text(expr) if expr is not None else ""}
            if formal is not None:
                attrs[name_key] = self._norm(formal)
                attrs["position"] = None
            else:
                attrs[name_key] = None
                attrs["position"] = position
                position += 1
            if kind is EdgeKind.CONNECTS:
                if expr is not None and expr.type != "open":
                    attrs["made_of"] = self._actual_facts(expr, genvars)
                port, select = self._formal(formal) if formal is not None else ("", "")
                if select:  # one connection for all pieces of a port (#789)
                    attrs[name_key] = port
                    if port in pieces:
                        pieces[port].append([select, attrs[value_key]])
                        continue
                    attrs["pieces"] = pieces[port] = [[select, attrs[value_key]]]
                elif port:
                    attrs[name_key] = port
                attrs["wildcard"] = False
            found.append((element, attrs))
        for element, attrs in found:
            if kind is EdgeKind.CONNECTS:
                texts = [attrs["expr_text"], *(actual for _at, actual in attrs.get("pieces", ()))]
                used = {vhdl_name(word) for text in texts for word in vhdl_identifiers(text)}
                if used & genvars:
                    attrs["genvars"] = sorted(used & genvars)
            self._ref(kind, inst.id, target, element, **attrs)

    def _formal(self, formal: TSNode) -> tuple[str, str]:
        """``(name, what stands behind it)`` of a formal in a port map (#789): ``("d",
        "(0)")`` of ``d(0)``, and of ``std_logic_vector(d(0))``, too. ``to_x(q)`` with a
        function of the design looks like an element, so the link tells them apart."""
        first = next((c for c in formal.children if c.is_named), None)
        while first is not None and is_library_name(first):
            names: list[tuple[str, TSNode]] = []
            for child in formal.children:
                if child.is_named and child.id != first.id:
                    self._collect_names(child, names)
            if len(names) != 1:
                return "", ""
            formal = names[0][1]
            first = next((c for c in formal.children if c.is_named), None)
        if first is None:
            return "", ""
        name = vhdl_name(self._text(first))
        return name, self._select_text(formal, "")

    # -- configurations ------------------------------------------------------------

    def _on_configuration(self, node: TSNode) -> None:
        name = self._unit_name(node)
        entity_node = self._child(node, "name")
        of_entity = ""
        if entity_node is not None:  # ``of work.top``, too
            of_entity = self._last_name(vhdl_name(self._text(entity_node)))
        if not name:
            return
        blocks = self._children(node, "block_configuration")
        arch = self._block_name(blocks[0])[0] if blocks else None
        cfg = self._new_node(
            NodeKind.CONFIGURATION,
            name,
            node,
            library=self.library,
            of_entity=of_entity or None,
            of_architecture=arch,
        )
        self._flush_uses(cfg, node)
        if of_entity:
            self._ref(
                EdgeKind.BINDS, cfg.id, of_entity, node, role="configures", library=self.library
            )
        for block in blocks:
            unit = {"of_entity": of_entity or None, "of_library": self.library}
            self._block_configuration(cfg, unit, block)

    def _block_name(self, block: TSNode) -> tuple[str | None, str | None]:
        """What the block configuration *block* is for: an architecture, a block or
        a generate statement, and which of its iterations or arms: ``("g",
        "0 to 3")`` for ``for g(0 to 3)``."""
        name = self._child(block, "name")
        first = next((c for c in name.children if c.is_named), None) if name is not None else None
        if name is None or first is None:
            return None, None
        index = self._child(name, "parenthesis_group")
        text = self._text(index).strip()[1:-1].strip() if index is not None else None
        return self._norm(first), text

    def _block_configuration(self, cfg: Node, unit: dict[str, Any], block: TSNode) -> None:
        """The bindings in *block*, the configuration of an architecture of *unit*,
        and in the blocks and component configurations inside it (#686)."""
        arch = self._block_name(block)[0]

        def visit(at: TSNode, scopes: list[list[str | None]]) -> None:
            where = {**unit, "block": arch, "scopes": scopes or None}
            for child in at.children:
                if child.type == "component_configuration":
                    self._component_configuration(cfg, where, child)
                elif child.type == "block_configuration":
                    visit(child, [*scopes, list(self._block_name(child))])

        visit(block, [])

    def _component_configuration(self, cfg: Node, where: dict[str, Any], node: TSNode) -> None:
        bound = self._binding(node)
        if bound is None:
            return
        if "target" in bound:
            self._binding_ref(cfg, {**where, **bound}, node)
        elif "port_map" in bound or "generic_map" in bound:
            added = {"target": bound["component"], "aspect": "incremental"}
            self._binding_ref(cfg, {**where, **bound, **added}, node)
        inner = self._children(node, "block_configuration")
        if not inner:
            return
        if bound.get("aspect") is None and "target" in bound:
            unit = {
                "of_entity": bound["target"],
                "of_library": bound["library"] or self.library,
            }
        else:  # the entity is known in pass 2 only
            unit = {"outer": {**where, **bound}}
        for block in inner:
            self._block_configuration(cfg, unit, block)

    def _on_configuration_specification(self, node: TSNode) -> None:
        """``for all : c use entity work.e;`` among the declarations of an
        architecture, a block or a generate statement (#686)."""
        arch = next(n for n in reversed(self.ir.nodes) if n.id == self.scope.node_id)
        if arch.kind is not NodeKind.ARCHITECTURE:
            return
        bound = self._binding(node)
        if bound is None or "target" not in bound:
            return
        where = {
            "of_entity": arch.attrs.get("of_entity"),
            "of_library": self.library,
            "block": arch.name,
            "blocks": self._block_numbers_of(node) or None,
        }
        self._binding_ref(arch, {**where, **bound}, node)

    def _binding_ref(self, src: Node, attrs: dict[str, Any], node: TSNode) -> None:
        attrs = dict(attrs)
        self._ref(EdgeKind.BINDS, src.id, attrs.pop("target"), node, role="binding", **attrs)

    def _binding(self, node: TSNode) -> dict[str, Any] | None:
        """Which instances of which component the component configuration or
        configuration specification *node* is for, and, unless it leaves that
        open, what it binds them to: ``target``, with the ``aspect``
        ``configuration`` or ``open`` where that is no entity. Its ``port_map`` and
        ``generic_map`` may stand without one: they add to another binding."""
        spec = self._child(node, "component_specification")
        inst_list = self._child(spec, "instantiation_list") if spec is not None else None
        component = self._component_name(self._child(spec, "name")) if spec is not None else ""
        if inst_list is None or not component:
            return None
        instances: object = [self._norm(c) for c in self._children(inst_list, "label")]
        if self._child(inst_list, "ALL") is not None:
            instances = "all"
        elif self._child(inst_list, "OTHERS") is not None:
            instances = "others"
        out: dict[str, Any] = {"component": component, "instances": instances}
        indication = self._child(node, "binding_indication")
        if indication is None:
            return out
        if ports := self._binding_ports(indication):
            out["port_map"] = ports
        if (generics := self._generic_overrides(indication)) is not None:
            out["generic_map"] = generics
        aspect = self._child(indication, "entity_aspect")
        if aspect is None:
            return out
        if self._child(aspect, "OPEN") is not None:
            return {**out, "target": component, "aspect": "open"}
        target, library, architecture = self._parse_unit_name(aspect)
        if not target:
            return out
        out |= {"target": target, "library": library, "architecture": architecture}
        if self._child(aspect, "configuration") is not None:
            out["aspect"] = "configuration"
        return out

    def _binding_ports(self, indication: TSNode) -> list[list[Any]] | None:
        """``[formal, names in its actual]`` for each port that the binding
        *indication* maps (``port map (cb => clk)``): the names are ports of the
        component, the formal is a position or, of a port of the entity, the names
        in it (``to_bit(q)`` and ``q(i)`` look alike before the link)."""
        aspect = self._child(indication, "port_map_aspect")
        assoc_list = self._child(aspect, "association_list") if aspect is not None else None
        if assoc_list is None:
            return None
        out: list[list[Any]] = []
        for at, element in enumerate(self._children(assoc_list, "association_element")):
            formal = self._child(element, "name")
            expr = self._child(element, "conditional_expression")
            names: list[tuple[str, TSNode]] = []
            if expr is not None:
                self._collect_names(expr, names)
            port = vhdl_identifiers(self._norm(formal)) if formal is not None else at
            out.append([port, sorted({name for name, _site in names})])
        return out

    _DISPATCH = {
        "library_clause": _on_library_clause,
        "use_clause": _on_use_clause,
        "entity_declaration": _on_entity,
        "architecture_definition": _on_architecture,
        "package_declaration": _on_package,
        "package_definition": _on_package,  # package body
        "context_declaration": _on_context,
        "configuration_declaration": _on_configuration,
        "configuration_specification": _on_configuration_specification,
        "generic_clause": _on_generic_clause,
        "port_clause": _on_port_clause,
        "signal_declaration": _on_signal,
        "attribute_specification": _on_attribute_specification,
        "component_declaration": _on_component_declaration,
        "process_statement": _on_process,
        "subprogram_declaration": _on_subprogram,
        "subprogram_definition": _on_subprogram,
        "component_instantiation_statement": _on_instantiation,
        "concurrent_simple_signal_assignment": _on_concurrent_assignment,
        "concurrent_conditional_signal_assignment": _on_concurrent_assignment,
        "concurrent_selected_signal_assignment": _on_concurrent_assignment,
    }


#: Validate the grammar's node-type surface once (the names the walker
#: dispatches on); a rename upstream would otherwise silently under-extract.
_grammar_validated = False


def _validate_vhdl_grammar() -> None:
    global _grammar_validated
    if _grammar_validated:
        return
    validate_grammar(
        VHDL_LANGUAGE,
        set(_Walker._DISPATCH)
        | {"identifier", "label", "label_declaration", "select_target", "aggregate"}
        | _SEQUENTIAL_ASSIGNMENTS
        | _SCOPE_STATEMENTS
        | _SCOPE_STOP,
        grammar="tree-sitter-vhdl grammar",
    )
    _grammar_validated = True


class VhdlParser:
    """Tree-sitter based VHDL pass-1 parser (M3)."""

    suffixes = SUFFIXES

    def __init__(self) -> None:
        _validate_vhdl_grammar()
        self._parser = TSParser(VHDL_LANGUAGE)

    def parse(self, path: Path, text: str, library: str = DEFAULT_LIBRARY) -> FileIR:
        """Parse one file into its per-file IR.

        *path* should be relative to the build root. *library* is the VHDL
        library this file compiles into (from the ``--lib``/config mapping;
        default ``work``) and is stamped on every design-unit node.
        """
        relpath = path.as_posix()
        ir = FileIR(path=relpath)
        file_node = Node(
            id=file_node_id(relpath),
            kind=NodeKind.FILE,
            name=path.name,
            qualified_name=relpath,
            file=relpath,
            language=Language.VHDL,
            attrs={"library": library},
        )
        ir.nodes.append(file_node)
        source = read_new_words(read_external_names(without_comments(text))).encode()
        try:
            tree = self._parser.parse(source)
            if (named := with_library(tree.root_node, source)) != source:
                source, tree = named, self._parser.parse(named)
            source, aliases = without_aliases(tree.root_node, source)
            if aliases is not None and aliases.edits:  # read ``x`` as ``v(1)`` (#691)
                tree = self._parser.parse(source)
            walker = _Walker(ir, relpath, source, library)
            if aliases is not None:
                walker.aliases = aliases.shared
                walker.assumed_ranges = aliases.assumed
                for (line, _name), message in sorted(aliases.warnings.items()):
                    ir.warnings.append(f"{relpath}:{line}: {message}")
            walker.scopes.append(_Scope(node_id=file_node.id, path=""))
            walker.visit(tree.root_node)
            _record_external_names(ir, text)
            _record_index_locals(ir, text)
            # #170: recognise protocol port groups from the unit's own ports.
            protocols.annotate_ir(ir)
        except Exception as exc:  # defensive: a walker bug must not abort the build
            ir.record_parse_error(f"{relpath}: internal parser error ({exc})")
        return ir
