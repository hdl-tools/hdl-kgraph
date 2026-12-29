"""SystemVerilog / Verilog parser backend (M1).

Implementation notes:

* One grammar serves both ``.v`` and ``.sv``: ``tree-sitter-systemverilog``
  (gmlarumbe), chosen by the bake-off recorded in docs/internals/grammar-bakeoff.md.
* The tree is walked manually with a ``node.type`` dispatch table (the Query
  API churned across py-tree-sitter releases; see ROADMAP Risk #5). Node-type
  names follow the IEEE 1800 BNF and were confirmed with
  ``scripts/grammar_bakeoff.py --dump-tree``.
* M1 extracts MODULE, INTERFACE, PACKAGE, PROGRAM, FUNCTION/TASK, PORT,
  PARAMETER, INSTANCE, TYPEDEF/STRUCT/ENUM, and CLASS (declaration + EXTENDS),
  with DECLARES edges locally and INSTANTIATES / CONNECTS / PARAMETERIZES /
  IMPORTS / EXTENDS recorded as :class:`UnresolvedRef` for the pass-2 linker.
* Files containing tree-sitter ERROR nodes still yield partial results; the
  error count is reported in ``FileIR.parse_error_count``.
* M2: ``parse`` accepts the preprocessor's line map. Spans and node ids then
  attribute to the *original* file and line — declarations spliced from a
  ``\\`include`` belong to the header, and nodes from non-selected
  both-branches regions carry ``attrs["conditional"]`` with their DECLARES
  edge and refs at ``CONFIDENCE_AMBIGUOUS``. A node straddling an include
  boundary keeps the start line's file with a collapsed span (documented
  limitation).
* M5 — dataflow, clocks, and verification constructs:

  - Module/interface/program-scope net and variable declarations become
    SIGNAL nodes (``attrs``: ``net_type``, ``type_text``, ``is_net``).
    Class properties and function/task locals deliberately do not.
  - ``assign`` statements and always blocks become PROCESS nodes named
    ``assign@<line>`` / ``always@<line>`` (``attrs["style"]``; explicit
    sensitivity lists in ``attrs["sensitivity"]`` as ``{"edge", "name"}``
    dicts — lists, never tuples, so cached IRs round-trip identically).
    A declaration initializer (``wire x = ...``) is its own ``assign@<line>``
    PROCESS with ``attrs["decl_init"]``, per the LRM equivalence. A
    whole-net copy (``assign a = b;``, bare identifiers on both sides) is
    recorded as ``attrs["net_aliases"]`` (``[[lhs, rhs], ...]``), and one
    inside an ``if``/``case`` generate construct also gets
    ``attrs["cond_generate"]`` (#198), as does an INSTANCE declared there.
    An AND/OR/NOT gate of bare identifiers (``assign gclk = clk & en;``)
    is recorded as ``attrs["gate_terms"]`` (``[[lhs, [terms]], ...]``,
    #216): the clock analysis takes one with exactly one clock term as a
    gated clock of that clock's domain.
  - An inverted whole net (``assign n = ~a;``, ``not (n, a);``) and a copy or an
    inverted net that a combinational ``always`` makes in its only assignment to
    it, under no condition, is recorded as ``attrs["moves"]``
    (``[[lhs, rhs, inverted], ...]``, #428), present only when non-empty and not
    in an ``if``/``case`` generate construct. With ``net_aliases`` it says through
    which nets a ``set_case_analysis`` value is carried.
  - A combinational ``always`` without conditions that copies parts of nets
    (``always_comb v = {b, a};``) has ``attrs["copies"]`` (``[[lhs, rhs], ...]``,
    #664): the text of every assignment to the nets that it only copies to.
  - A process in a generate ``for`` loop that names the loop's variable has
    ``attrs["loops"]`` for its clocks (#661), else ``attrs["index_loops"]`` with
    the same facts (#664): what its iterations are, for the bits it reads and writes.
  - A gate or switch primitive (``and u(x, a, b);``, ``not``/``buf``,
    ``bufif*``/``notif*``, MOS, ``cmos`` and pass switches; not pull gates)
    is a PROCESS of its own per instance, ``<type>@<line>`` with
    ``attrs["style"] = "gate"`` (#239): DRIVES its output (and inout)
    terminals, READS the rest, with the same register-transfer facts as the
    equivalent ``assign``. A user-defined primitive (UDP, #629) is a PRIMITIVE
    node with what its table does (``attrs["behaviour"]``) and each instance
    of one an INSTANCE like one of a module; the link adds its PROCESS, as the
    primitive may be declared in another file (:mod:`hdl_kgraph.graph.primitives`).
    A call to a task or function the design unit
    declares drives its ``output``/``inout``/``ref`` actuals; a same-file
    package or ``$unit`` subroutine's argument directions are used too. What
    a unit-local callee's body reads or writes of the unit's own ports and
    nets (through its own calls too) is read or written by the calling
    process (``role: "call"``). A call that several `` `ifdef `` branches
    declare counts for each declaration, at 0.6 for those that a compile
    without defines skips (#575).
  - A callee's use of a variable of a package or of ``$unit`` is the caller's, too
    (#704). In a subroutine of the unit it keeps its bare name if the unit imports
    or the file declares such names: the link tells it from a constant. In one of a
    package it is ``pk::v``, which the TASK or FUNCTION keeps in
    ``attrs["shared_use"]`` for the callers in other files. A design unit records
    ``attrs["task_calls"]`` for its expressions outside of processes.
  - A clocked process walks a task call it can inline as if the body were
    written at the call (#272): a task this file declares, called by its
    bare name, or a package task called as ``pkg::t()`` or by a name an
    ``import`` brings in (#284). A package declared in another file is
    resolved with *extern_tasks*: the ``arguments`` that pass 1 records on
    each package TASK and FUNCTION (#576), so any process's call of one
    drives its outputs, and the ``inline_source`` (the declaration's text) of
    a TASK whose body could be inlined anywhere. The process
    records ``attrs["task_calls"]`` (the ``pkg.name`` names it looked
    up in other files, present only when non-empty), which the pipeline uses
    to re-parse it when one of those changes.
  - A process whose reads depend on a select records ``attrs["select_drops"]``
    (``[[select, value, [names]], ...]``, #236, present only when non-empty):
    the names it no longer reads when the net *select* is tied to *value*
    (``"0"``/``"1"``) — read only in the other operand of a ``?:``, the
    ``if``/``else if`` arms or ``case`` items that value does not take, or
    the rest of an ``&``/``&&`` chain it makes 0 / ``||`` chain it makes 1
    (and of an ``and``/``nand``/``or``/``nor`` primitive). The CDC bridge
    and the RDC walk drop those reads when SDC case analysis ties the select.
  - A port connection inside a generate ``for`` loop records, on its CONNECTS
    ref, ``attrs["genvars"]``: the loop variables of the enclosing generate
    loops that its actual mentions (``.q_o(x[s])`` → ``["s"]``, #224). The
    linker uses it to tell a genvar select of a net from a run-time one.
  - A port connection whose actual is an expression records, on its CONNECTS
    ref, ``attrs["expr_facts"]`` (#520): what a continuous assign of it would,
    ``{"op", "data", "index"}`` and, when it has any, ``elements`` and
    ``select_drops``. Loop variables are left out.
  - DRIVES/READS refs go from the PROCESS to *root identifiers*:
    ``mem[addr] <= w`` drives ``mem`` and reads ``addr``/``w``;
    ``top.sub.sig`` reads ``top``. Subroutine callee names, ``pkg::`` scope
    prefixes, system tasks, and macro usages are excluded; names declared
    inside the block (for-loop variables, automatic locals) are too. A read has
    ``role: "loop"`` for a variable of the unit that the process only reads behind
    a loop of its own that sets it (#750). These
    refs resolve in pass 2 against the *enclosing unit's* PORT/SIGNAL
    children (see graph/builder.py), never by global name.
  - CLOCKED_BY/RESETS: one edge term in the event control → CLOCKED_BY at
    1.0 (``evidence: "sensitivity"``); several → the terms the outermost
    ``if``/``else if`` chain tests (``if (!x)``, ``if (x == 1'b0)``; #212,
    ``evidence: "reset_test"``) and reset-named terms (rst/reset/clr/clear)
    become RESETS at 1.0 (``async: True``) and a unique remaining term
    CLOCKED_BY at 1.0; else the one term the body does not use is the clock
    and the others are RESETS (``evidence: "body_read"``, #631); else each
    unclassified term is CLOCKED_BY at 0.4 (``evidence:
    "ambiguous_sensitivity"``) and the process gets ``unclear_clock``. A
    reset-named signal *read* in a clocked block is a sync-reset RESETS at 0.4
    (``evidence: "name"``).
  - PROPERTY/SEQUENCE/ASSERTION (labeled or ``assert@<line>``; statement
    flavor in ``attrs["statement"]``), COVERGROUP/COVERPOINT, CONSTRAINT,
    and CLOCKING_BLOCK nodes; ASSERTS_ON refs from assertion/property/
    sequence bodies (resolved to a sibling PROPERTY/SEQUENCE first, then
    PORT/SIGNAL), COVERS refs from coverpoint expressions, CLOCKED_BY from
    their clocking events. Immediate (procedural) assertions are out of
    scope for M5.
"""

from __future__ import annotations

import json
import re
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Callable, Collection, Container, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from itertools import product
from pathlib import Path
from typing import Any, NamedTuple

import tree_sitter_systemverilog
from tree_sitter import Language as TSLanguage
from tree_sitter import Node as TSNode
from tree_sitter import Parser as TSParser
from tree_sitter import Tree as TSTree

from hdl_kgraph.graph import protocols
from hdl_kgraph.graph.selects import SOME_BIT, is_part_copy, range_bounds, without_comments
from hdl_kgraph.ids import decl_node_id, file_node_id, unique_node_id
from hdl_kgraph.names import HierStep, any_element, hier_name, hier_steps, is_hier_name
from hdl_kgraph.parser import clock_macros, cut_statements, dropped_statements, member_lists
from hdl_kgraph.parser.base import (
    RESET_NAME_RE,
    SCOPED_KINDS,
    FileIR,
    UnresolvedRef,
    _WalkerBase,
    error_snippet,
    loop_nets,
    match_positional,
    net_term,
    reset_test_term,
    validate_grammar,
)
from hdl_kgraph.parser.branch_statements import Kind, split_statements
from hdl_kgraph.parser.dropped_statements import SyntaxErrorAt
from hdl_kgraph.parser.holds import Declared, UnitCopies, declared_range
from hdl_kgraph.parser.loop_heads import stepped
from hdl_kgraph.parser.package_tasks import (
    CALL_PATH_SEP,
    Formal,
    Moved,
    PackageTask,
    SharedUse,
    read_formals,
    stored_formals,
)
from hdl_kgraph.parser.positional import (
    Branches,
    covers_every_compile,
    is_skipped,
    own_branches,
    stored_branches,
)
from hdl_kgraph.parser.preprocessor import BranchTest, LineOrigin, same_compile
from hdl_kgraph.parser.primitives import UNKNOWN, behaviour_of, merged_behaviour
from hdl_kgraph.parser.sv_normalize import (
    BRANCH_COMMA,
    ORDERED_NAME,
    blank_comments,
    blank_open_attributes,
    normalize_sv_source,
    original_column,
    separate_branches,
    without_attributes,
)
from hdl_kgraph.schema import (
    CONFIDENCE_AMBIGUOUS,
    CONFIDENCE_HEURISTIC,
    CONFIDENCE_RESOLVED,
    Edge,
    EdgeKind,
    Language,
    Node,
    NodeKind,
)

SUFFIXES = frozenset({".v", ".vh", ".sv", ".svh"})
SYSTEMVERILOG_SUFFIXES = frozenset({".sv", ".svh"})

SV_LANGUAGE = TSLanguage(tree_sitter_systemverilog.language())

_HEADER_TYPES = frozenset(
    {
        "module_ansi_header",
        "module_nonansi_header",
        "interface_ansi_header",
        "interface_nonansi_header",
        "program_ansi_header",
        "program_nonansi_header",
    }
)

_IDENTIFIER_TYPES = ("simple_identifier", "escaped_identifier")
#: What stands before a name of a package: ``pk::`` of ``pk::v`` (#573).
_SCOPE_TYPES = ("package_scope", "class_qualifier")
#: What a name is declared in, for :meth:`_Walker._names_of`: a hierarchical name does
#: not start at it (#571).
_NAMING_TYPES = frozenset(
    {
        "ansi_port_declaration",
        "class_declaration",
        "covergroup_declaration",
        "enum_name_declaration",
        "for_variable_declaration",
        "function_body_declaration",
        "genvar_initialization",
        "let_declaration",
        "list_of_genvar_identifiers",
        "list_of_port_identifiers",
        "list_of_tf_variable_identifiers",
        "list_of_variable_identifiers",
        "list_of_variable_port_identifiers",
        "loop_variables",
        "net_decl_assignment",
        "package_import_item",
        "param_assignment",
        "property_declaration",
        "sequence_declaration",
        "task_body_declaration",
        "tf_port_item",
        "type_assignment",
        "type_declaration",
        "variable_decl_assignment",
    }
)
#: Those of them in which the names of types stand as well: the last one counts.
_LAST_NAME_TYPES = frozenset({"ansi_port_declaration", "package_import_item", "tf_port_item"})
#: Those with a name that a hierarchical name may start at.
_PATH_TYPES = frozenset(
    {"clocking_declaration", "name_of_instance", "generate_block", "seq_block", "par_block"}
)
#: What the names declared in it are seen in, and nowhere else.
_NAME_SCOPES = frozenset(
    {
        "class_declaration",
        "clocking_declaration",
        "covergroup_declaration",
        "function_body_declaration",
        "generate_block",
        "loop_generate_construct",
        "loop_statement",
        "par_block",
        "property_declaration",
        "seq_block",
        "sequence_declaration",
        "struct_union_member",
        "task_body_declaration",
    }
)
#: The first and last byte of one of these, ``None`` for the unit itself.
_Extent = tuple[int, int] | None
#: Name -> where it is declared, each with whether a hierarchical name may start at it.
_Declared = dict[str, dict[_Extent, bool]]
#: What :data:`_NAMING_TYPES` are looked for in.
_HOLDER_TYPES = frozenset(
    {
        "module_declaration",
        "interface_declaration",
        "program_declaration",
        "package_declaration",
        "bind_directive",
        "source_file",
    }
)
#: The children that hold the names of a non-ANSI port declaration (LRM
#: A.2.1.2/A.2.3): net-typed or implicit ``list_of_port_identifiers``, an
#: ``input`` variable's ``list_of_variable_identifiers``, and an ``output``
#: variable's ``list_of_variable_port_identifiers`` (``output reg q;``,
#: ``output logic q = 1'b0;``; #447).
_PORT_NAME_LISTS = (
    "list_of_port_identifiers",
    "list_of_variable_identifiers",
    "list_of_variable_port_identifiers",
)
#: Identifier-shaped words of an expression's text (genvar lookup, #224).
_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")

#: The dimensions behind a declared name (``logic q [4];``, ``typedef logic b_t [4];``).
_UNPACKED_DIMS = (
    "unpacked_dimension",
    "unsized_dimension",
    "associative_dimension",
    "queue_dimension",
)
#: The names a text selects from (``q [``), and an index that may be a constant:
#: numbers, names, ``$clog2`` and operators (#548).
_SELECTED_RE = re.compile(r"(?<![\w$.`:])((?:[A-Za-z_]\w*::)?[A-Za-z_]\w*)\s*\[")
_CONSTANT_INDEX_RE = re.compile(r"(?:\$clog2\b|(?:\$unit)?::|[\w'+\-*/%()<>])+")

#: The table of a user-defined primitive (#629).
_TABLE_RE = re.compile(r"\btable\b(.*?)\bendtable\b", re.DOTALL)
#: What may hold a dot that is none of the code: a comment or a string. And an
#: escaped identifier, which may hold any of the three (#548).
_OPAQUE_RE = re.compile(r"""//[^\n]*|/\*.*?(?:\*/|\Z)|"(?:\\.|[^"\\])*"|\\\S+""", re.DOTALL)
#: A name behind the dot of a hierarchical reference or a member (``u.q``,
#: ``g[0].q``), not one of a named connection (``.q(w)``).
_MEMBER_RE = re.compile(r"(?<=[\w$\]])\s*\.\s*(\\?[A-Za-z_][\w$]*|\\[\w$]+)")

_ESCAPE = "\\"
#: The label of a block, in front of it or behind its ``begin``.
_BLOCK_RE = re.compile(
    r"(?<![\w$\\])(?:(\\?[A-Za-z_][\w$]*|\\[\w$]+)\s*:\s*(?:begin|fork)(?![\w$])"
    r"|(?:begin|fork)\s*:\s*(\\?[A-Za-z_][\w$]*|\\[\w$]+))"
)

#: What reads nets of its design unit without a process, connection or
#: assignment that says so in the graph (#548): each name in it counts.
_UNSEEN_TYPES = frozenset(
    {
        "ERROR",
        "checker_instantiation",
        "class_declaration",
        "clocking_declaration",
        "let_declaration",
        "net_alias",
        "procedural_continuous_assignment",
    }
)

#: The name :func:`_fill_leading_blanks` puts in a leading blank of a
#: positional connection list, ``cap u(, clk, d)`` (#508).
_OPEN_CONNECTION = "__hdl_kgraph_open__"
#: A ``(`` with only white space and comments up to a ``,``. A ``.`` behind it
#: starts a connection by name, and such a list has no blanks.
_LEADING_BLANK_RE = re.compile(
    rb"\((?:\s|//[^\n]*\n|/\*.*?\*/)*,(?!(?:\s|//[^\n]*\n|/\*.*?\*/)*\.)", re.DOTALL
)

#: An instance in a list of them. The grammar takes ``cap u (q[2], clk);`` for one
#: of a user-defined primitive, whose first terminal is an lvalue (#569).
_INSTANCE_TYPES = ("hierarchical_instance", "udp_instance")
#: What has subroutines that a call may reach through an instance or a port (#721).
_CALLED_UNITS = frozenset({"module_declaration", "interface_declaration", "program_declaration"})
#: How many instances such calls are followed through.
MAX_THROUGH = 16
_CONNECTION_TYPES = ("ordered_port_connection", "output_terminal", "input_terminal")
#: Those in a list with named ones of another branch (:meth:`_Walker._by_style`), too.
_ORDERED_TYPES = (*_CONNECTION_TYPES, "expression")

#: Scopes whose nets/variables are design signals (dataflow endpoints).
_DATAFLOW_SCOPE_KINDS = frozenset({NodeKind.MODULE, NodeKind.INTERFACE, NodeKind.PROGRAM})

#: Procedural/continuous assignment node types (lvalue child + RHS).
#: ``s++`` is one (#660), also inside an expression. A ``variable_assignment`` is
#: one only in an ``assign`` or a ``force`` (:meth:`_Walker._is_assignment`): the
#: grammar has it for a streaming target there, and for the start of a ``for`` loop.
_ASSIGNMENT_TYPES = frozenset(
    {
        "nonblocking_assignment",
        "operator_assignment",
        "inc_or_dec_expression",
        "net_assignment",
        "variable_assignment",
    }
)
#: Those whose value a later statement of the same process sees.
_BLOCKING_TYPES = frozenset({"operator_assignment", "inc_or_dec_expression"})

#: ``force``, ``release`` and the ``assign`` and ``deassign`` of a process.
_FORCE_TYPE = "procedural_continuous_assignment"

_STEP_RE = re.compile(r"\+\+|--")

#: What makes a process wait in its body (#631), as a testbench does.
_WAIT_TYPES = frozenset({"event_control", "wait_statement", "procedural_timing_control_statement"})
#: What lets another process run before the rest of this one does (#750).
_PAUSE_TYPES = frozenset(
    {"event_control", "delay_control", "cycle_delay", "wait_statement", "par_block"}
)
#: A ``for`` loop that sets a variable it does not declare.
_SHARED_LOOP_RE = re.compile(r"\bfor\s*\(\s*\w+\s*=")
#: System functions whose value the arguments alone give, for a constant index (#767).
_PURE_FUNCTIONS = frozenset(
    {"$bits", "$clog2", "$high", "$left", "$low", "$right", "$signed", "$size", "$unsigned"}
)
#: Nodes that hold their statements in the order they run in.
_SEQUENCE_TYPES = frozenset({"seq_block", "function_body_declaration", "task_body_declaration"})
#: Nodes around one statement.
_STATEMENT_TYPES = frozenset(
    {
        "statement_or_null",
        "statement",
        "statement_item",
        "function_statement_or_null",
        "function_statement",
    }
)
#: A net name with the word for a clock in it (`core_clk`, `ck_i`, `clkdiv2`).
_CLOCK_WORD_RE = re.compile(r"(?:^|_)(?:clk|clock|ck)|(?:clk|clock|ck)(?:$|_)", re.IGNORECASE)
#: One bit of a net, by its number.
_BIT_TERM_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*\[\d+\]")

#: Statements whose children are alternatives (#261): an ``if``/``else if``
#: chain, a ``case`` (its items), a ``randcase``, a ``fork`` (its order is not
#: defined, so each statement is taken as an alternative of the others).
_ALTERNATIVE_TYPES = frozenset(
    {"conditional_statement", "case_statement", "randcase_statement", "par_block"}
)
_CASE_ITEM_TYPES = frozenset(
    {"case_item", "case_inside_item", "case_pattern_item", "randcase_item"}
)

#: One blocking assignment's value as the register-transfer facts see it
#: (#261): ``(op, data roots, index roots)``.
_BlockingDef = tuple[str, tuple[str, ...], tuple[str, ...]]
#: What a clocked process gives a net: ``(lhs, op, data roots, index roots)``.
_Fact = tuple[str, str, tuple[str, ...], tuple[str, ...]]
#: Where a variable of a process is not followed in statement order (#801).
_OUT_OF_ORDER_TYPES = frozenset(
    {
        "assignment_pattern",
        "bit_select",
        "class_new",
        "constant_range",
        "function_subroutine_call",
        "inc_or_dec_expression",
        "indexed_range",
        "loop_statement",
        "method_call",
        "par_block",
        "select",
        "streaming_concatenation",
        "subroutine_call_statement",
        "tf_call",
    }
)
#: The blocking assignments that may reach a point of a clocked process:
#: name -> (their values, whether the register's value may still reach).
_BlockingState = dict[str, tuple[frozenset[_BlockingDef], bool]]

#: Task-body nodes a clocked process does not inline a call through (#272):
#: timing controls, ``wait``, jumps, ``disable``, event triggers, procedural
#: ``assign``/``force``, and calls (which could recurse or have effects).
_NO_INLINE_TYPES = frozenset(
    {
        "procedural_timing_control_statement",
        "event_control",
        "delay_control",
        "delay_or_event_control",
        "cycle_delay",
        "wait_statement",
        "jump_statement",
        "disable_statement",
        "event_trigger",
        "procedural_continuous_assignment",
        "tf_call",
        "method_call",
    }
)

#: What :meth:`_Walker._skipped_statements` takes out of a task's body.
_SKIPPABLE_TYPES = frozenset({"statement_or_null", "block_item_declaration", "case_item"})

#: The longest package task declaration whose text pass 1 keeps for inlining
#: in another file (#284, ``attrs["inline_source"]``), in characters.
INLINE_SOURCE_MAX = 4096

#: Starts the line in front of such a text that lists the task's arguments, each
#: a :class:`Formal`, when some are of an `` `ifdef `` branch (#510). A comment,
#: so the text stays a declaration.
_FORMALS_PREFIX = "// hdl-kgraph arguments: "

#: With how many conditions a call's subroutine is looked up for every combination
#: (#575); with more, for each branch that declares one.
_MAX_CALL_CONDITIONS = 6

#: The types of one word that are no interface (:meth:`_Walker._may_be_bus`).
_BUILT_IN_TYPES = frozenset(
    {
        *("bit", "byte", "int", "integer", "logic", "longint", "real", "realtime", "reg"),
        *("shortint", "shortreal", "string", "time", "chandle", "event", "supply0", "supply1"),
        *("tri", "tri0", "tri1", "triand", "trior", "trireg", "uwire", "wand", "wire", "wor"),
    }
)
_SUBROUTINE_TYPES = frozenset({"function_declaration", "task_declaration"})
#: Design-unit declarations: the upward climb for a generate ancestor stops here.
#: A ``bind`` is one, too: what is in it belongs to the unit it names (#578).
_UNIT_DECL_TYPES = frozenset(
    {
        "module_declaration",
        "interface_declaration",
        "program_declaration",
        "bind_directive",
        "source_file",
    }
)

#: What wraps an item of a design unit's own scope: the grammar's item nodes
#: (a unit with a non-ANSI header) and ``generate ... endgenerate``, which is
#: no scope (§27.3). Anything else (a generate block, a ``begin``/``end``) is.
_UNIT_ITEM_TYPES = frozenset({"module_item", "interface_item", "program_item", "generate_region"})

#: What a header declares outside of any scope, that has names of its own inside.
_REPEATED_TYPES = frozenset(
    {
        "module_declaration",
        "interface_declaration",
        "program_declaration",
        "package_declaration",
        "class_declaration",
        "udp_declaration",
    }
)
#: Generate constructs (IEEE 1800 §27.6 numbers them per scope, #393).
_GENERATE_CONSTRUCTS = frozenset({"loop_generate_construct", "conditional_generate_construct"})

#: Declarations whose first identifier is a name the scope declares, which
#: an implicit ``genblk<n>`` must not reuse (§27.6, #393).
_DECLARED_NAME_TYPES = frozenset(
    {
        "name_of_instance",
        "param_assignment",
        "type_assignment",
        "variable_decl_assignment",
        "net_decl_assignment",
        "genvar_identifier",
    }
)


def _chain_block(block: TSNode) -> bool:
    """IEEE 1800 §27.5: the block of an ``if`` or ``case`` that is another
    ``if`` or ``case`` without ``begin`` / ``end`` around it (a chained ``else
    if``) is not a scope of its own between the two. With ``begin`` / ``end`` it
    is one, unnamed or not (#690)."""
    if block.type != "generate_block":
        return False
    items = block.children
    return (
        block.parent is not None
        and block.parent.type in ("if_generate_construct", "case_generate_item")
        and len(items) == 1
        and items[0].type == "conditional_generate_construct"
    )


def _has_unnamed(generate: list[str]) -> bool:
    """Some scope of an INSTANCE ``generate`` attr is an unnamed block."""
    return any(not scope.removesuffix("[]") for scope in generate)


#: Expression node types a *plain copy* RHS may consist of (#190): bare
#: identifiers (any select's index is recorded separately), concatenations,
#: parentheses and literals. Anything else is an operator, a call or a cast,
#: i.e. combinational logic.
_COPY_RHS_TYPES = frozenset(
    {
        "expression",
        "primary",
        "mintypmax_expression",
        "concatenation",
        "multiple_concatenation",
        "(",
        ")",
        "{",
        "}",
        ",",
    }
)

#: One name and a constant or run-time select of it, without blanks.
_PART_RE = re.compile(r"([A-Za-z_][\w$]*)((?:\[[^\[\]]+\])+)")
#: ``1'b0``, one bit.
_ZERO_BIT_RE = re.compile(r"1'[bBdDhHoO]0")

#: A select that names another part for each value of a genvar in it (#749):
#: ``[g]``, ``[g][0].a``; not ``[g/2]``, and no range, which may overlap.
_STEP_SELECT_RE = re.compile(r"(?:\[\w+\]|\.\w+)+")
#: A member in a select.
_SELECTED_MEMBER_RE = re.compile(r"\.\w+")
#: What may declare a parameter that hides one of the design unit.
_HIDING_TYPES = _UNIT_DECL_TYPES | _SUBROUTINE_TYPES | {"generate_block", "seq_block", "par_block"}

#: The types that hold each value of a genvar, and a name in a cast to one of them.
_INDEX_TYPES = r"(?:int|integer|longint)"
_INDEX_DECL_RE = re.compile(rf"(?:(?:automatic|static|var)\s+)*{_INDEX_TYPES}\b")
_CAST_NAME_RE = re.compile(rf"{_INDEX_TYPES}'\(([A-Za-z_]\w*)\)")

#: The assignment ops that only move bits, some inverted (#606), least first.
_MOVES = ("copy", "invert", "not")

#: Gate-primitive instance node types (#239), one per gate/switch flavour.
_GATE_INSTANCE_TYPES = frozenset(
    {
        "n_input_gate_instance",
        "n_output_gate_instance",
        "enable_gate_instance",
        "mos_switch_instance",
        "cmos_switch_instance",
        "pass_switch_instance",
        "pass_enable_switch_instance",
    }
)
#: Gate terminals a primitive reads (data, enable and MOS control terminals).
_GATE_INPUT_TERMINALS = frozenset(
    {"input_terminal", "enable_terminal", "ncontrol_terminal", "pcontrol_terminal"}
)
#: Gate types whose bare-identifier form is an AND/OR/NOT gate (#216 facts).
_GATE_TERM_TYPES = frozenset({"and", "or", "nand", "nor", "not"})
#: Single-bit literal spellings a select is compared with (#236), by value.
_BIT_LITERALS = {
    text: value
    for value in ("0", "1")
    for text in (value, f"1'b{value}", f"1'h{value}", f"1'd{value}", f"'{value}", f"'b{value}")
}
#: Equality operators a select test may use (#236): ``True`` for the negated ones.
_EQ_OPS = {"==": False, "===": False, "!=": True, "!==": True}
#: AND-like / OR-like operators a tied operand folds (#236). Bitwise ``|`` is
#: not folded: a 1-bit operand of 1 sets only bit 0 of a wider result.
_AND_OPS = frozenset({"&", "&&"})
_OR_OPS = frozenset({"||"})
#: Subroutine argument directions that drive the actual (#239); ``ref`` too.
_OUT_DIRECTIONS = frozenset({"output", "inout", "ref"})
_IN_DIRECTIONS = frozenset({"input", "inout", "ref"})


def _flip_bit(value: str) -> str:
    return "1" if value == "0" else "0"


#: A generate ``for`` loop header with literal bounds and a unit step
#: (#349): ``for (genvar i = 0; i < 4; i++)``.
_LOOP_HEAD_RE = re.compile(
    r"for\s*\(\s*(?:genvar\s+)?(?P<v>\w+)\s*=\s*(?P<a>\d+)\s*;"
    r"\s*(?P=v)\s*(?P<op><=|>=|<|>)\s*(?P<b>\d+)\s*;"
    r"\s*(?:(?P=v)\s*(?P<p1>\+\+|--)|(?P<p2>\+\+|--)\s*(?P=v)"
    r"|(?P=v)\s*(?P<p3>[+-])=\s*1|(?P=v)\s*=\s*(?P=v)\s*(?P<p4>[+-])\s*1)\s*\)\s*$"
)


#: Net name -> the selects it is named with, ``""`` for all of the net (#632).
_Parts = dict[str, set[str]]
#: What a variable of a process holds: the ``op`` that moves it there, the parts of the
#: nets that it is made of, and which of them are in an index (#767).
_Source = tuple[str, _Parts, frozenset[str]]
_NOTHING: _Source = ("copy", {}, frozenset())


def _known_parts(parts: _Parts) -> dict[str, list[str]]:
    """The nets of *parts* that are never named whole, with their selects."""
    return {name: sorted(texts) for name, texts in sorted(parts.items()) if "" not in texts}


def _loop_range(head: str) -> list[int] | None:
    """The index range ``[low, high]`` of the generate ``for`` loop whose
    header (``for (...)``, up to its block) is *head* (#349), or ``None``."""
    m = _LOOP_HEAD_RE.search(head)
    if m is None:
        return None
    a, b, op = int(m["a"]), int(m["b"]), m["op"]
    up = (m["p1"] or m["p2"] or m["p3"] or m["p4"])[0] == "+"
    if up and op in ("<", "<="):
        lo, hi = a, b - 1 if op == "<" else b
    elif not up and op in (">", ">="):
        lo, hi = b + 1 if op == ">" else b, a
    else:
        return None
    return [lo, hi] if lo <= hi else None


#: A generate ``for`` loop header with symbolic bounds and a unit step (#370):
#: ``for (genvar i = 0; i < N; i++)``.
_LOOP_EXPR_HEAD_RE = re.compile(
    r"for\s*\(\s*(?:genvar\s+)?(?P<v>\w+)\s*=\s*(?P<a>[^;]+?)\s*;"
    r"\s*(?P=v)\s*(?P<op><=|>=|<|>)\s*(?P<b>[^;]+?)\s*;"
    r"\s*(?:(?P=v)\s*(?P<p1>\+\+|--)|(?P<p2>\+\+|--)\s*(?P=v)"
    r"|(?P=v)\s*(?P<p3>[+-])=\s*1|(?P=v)\s*=\s*(?P=v)\s*(?P<p4>[+-])\s*1)\s*\)\s*$"
)


def _loop_stride(head: str) -> list[str] | None:
    """The bounds of the generate loop with the header *head* if its step is not 1
    (:func:`~hdl_kgraph.parser.loop_heads.stepped`, #797)."""
    found = stepped(head) if _loop_range(head) is None and _loop_expr(head) is None else None
    return found[1] if found is not None and found[1][4] != "1" else None


def _loop_expr(head: str) -> list[str] | None:
    """Symbolic bound specification ``[a_expr, op, b_expr, dir]`` of a
    generate ``for`` loop whose bounds are not plain integer literals (#370),
    or ``None`` when literal or not unit-step."""
    if _LOOP_HEAD_RE.search(head) is not None:
        return None
    m = _LOOP_EXPR_HEAD_RE.search(head)
    if m is None:
        return None
    op = m["op"]
    up = (m["p1"] or m["p2"] or m["p3"] or m["p4"])[0] == "+"
    if (up and op in ("<", "<=")) or (not up and op in (">", ">=")):
        return [m["a"].strip(), op, m["b"].strip(), "+" if up else "-"]
    return None


class InnerLoop(NamedTuple):
    """A ``for`` or ``foreach`` loop of a process (#797)."""

    #: The extent of its body.
    start: int
    end: int
    #: Its variables: each with its name in ``attrs["inner_loops"]``, which no other loop,
    #: net or parameter has, and its bounds (:func:`~hdl_kgraph.parser.loop_heads.stepped`,
    #: or ``["in", net, dimension]``).
    vars: dict[str, tuple[str, list[str]]]


class _Argument(NamedTuple):
    """An argument of a task or function call."""

    node: TSNode  # a comma for a blank
    blank: bool
    #: From an `` `ifdef `` branch that a compile without defines skips, though
    #: it reads the call (#510).
    conditional: bool
    formal: Formal | None  # the one it binds to


class _Effects(NamedTuple):
    """The unit signals a subroutine's body reads and writes, and those of them
    that it does in a compile without defines too (#575)."""

    reads: frozenset[str] = frozenset()
    writes: frozenset[str] = frozenset()
    sure_reads: frozenset[str] = frozenset()
    sure_writes: frozenset[str] = frozenset()
    #: Those that it reads only behind a loop that sets them, not among ``reads``
    #: (:meth:`_Walker._loop_variables`).
    loops: frozenset[str] = frozenset()


@dataclass
class _Subroutine:
    """A function or task a process may call (#239).

    ``formals`` are its arguments in declaration order, one per `` `ifdef ``
    branch that declares it. ``decl`` is the
    declaration when the subroutine is declared in the calling design unit:
    only then can its body touch the unit's signals (``effects``, memoized).
    """

    name: str
    formals: list[Formal]
    decl: TSNode | None
    effects: _Effects | None = None
    #: The other files' package subroutines (``pkg.name``) its body may call (#576).
    wanted: frozenset[str] = frozenset()
    busy: bool = False
    #: The declaration wherever it is (this unit, a package or ``$unit`` of
    #: the same file, or a package task of another file parsed from its
    #: ``inline_source``, #284): what a clocked process may inline (#272).
    source: TSNode | None = None
    #: Name -> the generate blocks that the declarations are in whose bodies say
    #: it, for a name that a block declares (:meth:`_Walker._said_in`, memoized).
    said_in: dict[str, frozenset[tuple[int, ...]]] | None = None
    #: The `` `ifdef `` branches the declaration is in (#575).
    branches: Branches = ()
    #: What the code that *source* leaves out moves (#576), for one of another file.
    skipped: tuple[Moved, ...] = ()
    #: :meth:`_Walker._inline_body`, once asked for: ``[None]`` for a body that
    #: is not inlined.
    inline: list[_InlineBody | None] = field(default_factory=list)
    #: The scope whose names its body sees (#704): ``""`` for the design unit, a
    #: package, ``$unit``, or ``@bif`` for that of a unit called from outside (#721).
    home: str = ""
    #: The instance or interface port that a call names before it (``b.put(x)``).
    path: str = ""
    #: What its body uses of packages, for one that is not of the unit (memoized),
    #: and the subroutines of this file that it calls. A net of its own unit is ``.d``.
    shared: SharedUse | None = None
    local_calls: list[tuple[_Subroutine, bool]] = field(default_factory=list)

    def __post_init__(self) -> None:
        selected = {f.name for f in self.formals if not f.conditional}
        #: The places of a call by position: an argument that several branches
        #: declare is one, that of a compile without defines (#408, #510).
        self.ports = [f for f in self.formals if not (f.conditional and f.name in selected)]
        #: Argument name -> direction, that compile's too.
        self.directions = {f.name: f.direction for f in self.ports}

    def formal(self, name: str, here: Sequence[BranchTest]) -> Formal | None:
        """The argument *name* as the compile that reads the branch *here* has
        it, else as one without defines has it."""
        named = [f for f in self.formals if f.name == name]
        there = [f for f in named if same_compile(here, f.branches)]
        found = there or [f for f in named if not f.conditional] or named
        return found[-1] if found else None


class _InlineBody(NamedTuple):
    """The body of a task that a call may inline (#272)."""

    body: TSNode
    locals_: frozenset[str]
    writes: set[str]
    reads: set[str]
    free: set[str]  # those of both that are neither arguments nor locals
    #: What the code of skipped `ifdef branches that *body* lacks moves (#576).
    skipped: tuple[Moved, ...]


class _Callee(NamedTuple):
    """A declaration that a call means in some compile (#575)."""

    sub: _Subroutine
    #: Only in a compile with a define that the call itself does not need, or one
    #: of several that a compile may mean.
    skipped: bool = False
    #: What else that compile has, beside the branches of the call.
    compile: Branches = ()
    #: The only one that this compile may mean.
    alone: bool = True


class _CallFlow(NamedTuple):
    """What one call moves."""

    driven: list[TSNode]  # the root nodes of the actuals it drives
    data: set[str]  # the roots of the input (and inout) actuals
    selects: set[str]  # the names inside an output actual's selects
    effects: _Effects


class _Sites(NamedTuple):
    """The nodes of a region that name what it drives and reads, and those that
    it does only with another declaration of a subroutine (#575)."""

    drives: list[TSNode]
    reads: list[TSNode]
    skipped_drives: list[TSNode]
    skipped_reads: list[TSNode]


#: Name, labels and extents of the generate blocks around it, and the design unit.
_Instance = tuple[str, list[str], list[tuple[int, int]], str]

#: A package that is imported, and the `ifdef branches of that import.
_Import = tuple[str, Branches]


@dataclass
class _Inline:
    """A task call a clocked process walks as if written in place (#272).

    ``rename`` maps each formal argument to the caller's net bound to it;
    ``locals_`` are the task's own declarations, and the arguments of a skipped
    `` `ifdef `` branch the call does not give (#510).
    """

    body: TSNode
    rename: dict[str, str]
    locals_: frozenset[str]
    #: What the code of skipped branches that *body* lacks moves, in the task's names.
    skipped: tuple[Moved, ...] = ()


# Anchored to whole `_`-delimited tokens (optionally with an `_n`/`_b` polarity
# suffix) so a control name like ``rst``/``rst_n``/``sys_rst`` matches but a data
# name that merely contains the substring (``clear_count``, ``reset_value``,
# ``restart_addr``) does not. See issue #76.

_ASSERT_STATEMENT_TYPES = {
    "assert_property_statement": "assert",
    "assume_property_statement": "assume",
    "cover_property_statement": "cover",
    "cover_sequence_statement": "cover",
    "restrict_property_statement": "restrict",
}


def _line_span(node: TSNode) -> tuple[int, int]:
    return (node.start_point[0] + 1, node.end_point[0] + 1)


@dataclass(frozen=True)
class _PortDecl:
    """What one declaration of a port says about its direction and type (#450).

    A non-ANSI port may be declared twice in the body, as a port
    (``output [7:0] q;``) and as a net or variable (``reg [7:0] q;``, LRM
    §23.2.2.1): one object, so both describe its PORT node."""

    #: ``"header"`` (an ANSI port, complete as it is), ``"port"`` (a body
    #: ``port_declaration``) or ``"body"`` (a net or variable declaration).
    origin: str
    #: From an `` `ifdef `` branch a compile without defines skips.
    conditional: bool
    direction: str = ""
    type_text: str = ""
    net_type: str = ""
    unpacked_dims: str = ""
    is_net: bool | None = None
    attributes: Mapping[str, str] | None = None


#: The part of a declared type two declarations of one port may split
#: (``output signed [7:0] q; reg q;``): keyword, signing, packed dimensions.
_VECTOR_DECL_RE = re.compile(
    r"\s*(?P<base>reg|logic|bit)?\s*(?P<sign>signed|unsigned)?\s*(?P<dims>\[.*\])?\s*", re.DOTALL
)


def _merged_type(port: str, body: str) -> str:
    """The type text of a port declared as *port* and redeclared as *body*:
    *body*, with the signing and packed range only *port* gives. A type that
    takes neither (``integer``, a typedef) is kept whole."""
    if not port or not body:
        return body or port
    declared, redeclared = _VECTOR_DECL_RE.fullmatch(port), _VECTOR_DECL_RE.fullmatch(body)
    if redeclared is None:
        return body
    if declared is None:
        return port
    if not any(declared[part] and not redeclared[part] for part in ("base", "sign", "dims")):
        return body
    parts = (redeclared[part] or declared[part] for part in ("base", "sign", "dims"))
    return " ".join(part for part in parts if part)


def _plain_code(text: str) -> str:
    """The SystemVerilog *text* without comments and strings, characters of an
    escaped identifier that no plain one has as ``_``."""

    def plain(match: re.Match[str]) -> str:
        held = match[0]
        return _ESCAPE + re.sub(r"[^\w$]", "_", held[1:]) if held[0] == _ESCAPE else " "

    return _OPAQUE_RE.sub(plain, text)


def _behind(path: str, name: str) -> str:
    """The *name* of a net or a path in the unit at *path*, for the unit that *path*
    starts in."""
    if not path or not name:
        return path or name
    return f"{path}.{any_element(name)}"


def _member_names(code: str) -> set[str]:
    """The names behind a dot in *code* (:func:`_plain_code`), each with the one
    before the dot (``u.q`` of ``top.u[0].q[2]``, ``.q`` if it is no plain name):
    every net a hierarchical reference in it can end at is among them (#548)."""
    return {
        f"{_name_before(code, match.start())}.{match[1].lstrip(_ESCAPE)}"
        for match in _MEMBER_RE.finditer(code)
    }


def _name_before(code: str, end: int) -> str:
    """The name that ends at *end* in *code*, but for its selects (``u`` of
    ``u[0]``); ``""`` for anything else."""
    depth = 0
    while end and (depth or code[end - 1] in "] \t\r\n"):
        end -= 1
        depth += {"]": 1, "[": -1}.get(code[end], 0)
    start = end
    while start and (code[start - 1].isalnum() or code[start - 1] in "_$"):
        start -= 1
    name = code[start:end]
    return "" if name[:1].isdigit() or code[:start].endswith("`") else name


def _by_origin(decls: list[_PortDecl]) -> tuple[_PortDecl, _PortDecl, _PortDecl]:
    """The first header, port and body declaration of one port's *decls*."""
    first: dict[str, _PortDecl] = {}
    for decl in decls:
        first.setdefault(decl.origin, decl)
    none = _PortDecl(origin="", conditional=False)
    return first.get("header", none), first.get("port", none), first.get("body", none)


def _declared_type(decls: list[_PortDecl]) -> tuple[str, str]:
    """``(type text, unpacked dimensions)`` that *decls* give one port."""
    header, port, body = _by_origin(decls)
    return (
        header.type_text or _merged_type(port.type_text, body.type_text),
        header.unpacked_dims or body.unpacked_dims or port.unpacked_dims,
    )


class _PortHeader(NamedTuple):
    """What an ANSI port has for a port behind it to continue (LRM §23.2.2.3,
    #482). What is not its own is right for the compile that reads its branch,
    and so for a port of the same branch only (#488)."""

    branches: tuple[BranchTest, ...]  # what the `ifdef branches it is in take
    direction: str
    type_text: str
    own_direction: bool
    own_type: bool
    bus: bool  # of an interface port, which has no direction (#542)


@dataclass
class _PortCopy:
    """One place of a port list that declares *port* (#579)."""

    port: Node
    branches: list[list[Any]]  # of the unit's own `ifdefs
    kept: bool  # *port* is made from it


@dataclass
class _Scope:
    """One level of the declaration-scope stack."""

    node_id: str
    path: str  # dotted qualified-name prefix ("" for file scope)
    # what the `ifdef branches it starts in depend on
    branches: tuple[BranchTest, ...] = ()
    kind: NodeKind | None = None
    port_index: int = 0
    param_index: int = 0
    # what a later ANSI port may take over from the ones before it (#482)
    port_headers: list[_PortHeader] = field(default_factory=list)
    # name -> PORT node, for non-ANSI direction back-fill
    ports: dict[str, Node] = field(default_factory=dict)
    # every PORT node, a name's repeated copies included (#444)
    port_nodes: list[Node] = field(default_factory=list)
    # every copy of a port that the port list holds, in source order (#579)
    port_copies: list[_PortCopy] = field(default_factory=list)
    # names of ports the header does not list, made by a body declaration
    body_ports: set[str] = field(default_factory=set)
    # name -> every declaration of that port so far (#450)
    port_decls: dict[str, list[_PortDecl]] = field(default_factory=dict)
    # name -> SIGNAL nodes the unit body declares outside any inner block, for
    # a port declaration that follows (``reg q; output q;``, #450)
    signals: dict[str, list[tuple[Node, _PortDecl]]] = field(default_factory=dict)

    def child_path(self, name: str) -> str:
        return f"{self.path}.{name}" if self.path else name


class _Walker(_WalkerBase[_Scope]):
    #: SV skips an ERROR subtree (partial results from the siblings).
    ERROR_POLICY = "skip"

    def __init__(
        self,
        ir: FileIR,
        relpath: str,
        language: Language,
        source: bytes,
        line_map: Sequence[LineOrigin] | None = None,
        extern_tasks: Mapping[str, str | Sequence[PackageTask]] | None = None,
        text: str = "",
    ) -> None:
        self.ir = ir
        self.relpath = relpath
        self.language = language
        self.source = source
        self.line_map = line_map
        #: What *source* was normalized from, and its lines on first use (#435).
        self._parsed_text = text
        self._parsed_lines: list[str] | None = None
        self.scopes: list[_Scope] = []
        self._used_ids: set[str] = set()
        self._header_file_ids: set[str] = set()
        #: Subroutines a call in the current design unit can reach (#239): those
        #: the unit declares and those of the file, by name (:meth:`_declared`).
        self._unit_subs: dict[str, list[_Subroutine]] = {}
        self._file_subs: dict[str, list[_Subroutine]] | None = None
        #: Port and net/variable names the current design unit declares (#239).
        self._unit_names: frozenset[str] = frozenset()
        #: Its name, and :meth:`_names_of` by the text it is of (#571).
        self._unit_name = ""
        self._declared_in: dict[int, tuple[TSNode, _Declared]] = {}
        #: Those of them that a generate block declares (#476).
        self._block_nets: frozenset[str] = frozenset()
        #: Name -> where the process walked last reads it: ``None`` for its own
        #: scope, or the blocks a subroutine it calls is in (#476).
        self._read_in: dict[str, set[tuple[int, ...] | None]] = {}
        #: The plain copies of the current design unit (#621).
        self._copies = UnitCopies()
        #: Task calls the clocked process being walked inlines, by call node
        #: id, and the one whose body is being walked (#272). A call that may
        #: mean several has each; None for one that is not inlined (#575).
        self._inlines: dict[int, list[_Inline | None]] = {}
        self._inline_frame: _Inline | None = None
        #: The parts of nets that the assignments of the process in hand read or write
        #: in a generate loop (#773), ``None`` when they are not all known.
        self._loop_parts: _Parts | None = None
        #: The :meth:`_find_inner_loops` of the process in hand.
        self._inner_loops: list[InnerLoop] = []
        #: The :meth:`_loop_variables` of the process in hand.
        self._own_loops: frozenset[str] = frozenset()
        #: Name -> the extents that a process declares it in, where the name alone does
        #: not tell what is meant in the process (:meth:`_find_homonyms`).
        self._homonyms: dict[str, list[tuple[int, int]]] = {}
        self._inline_blocking: set[str] = set()
        #: The variables of the clocked process at hand that are followed (#801), and what the
        #: declarations of them load: :meth:`_followed_variables`.
        self._followed: dict[str, TSNode | None] = {}
        self._followed_made: set[_Fact] = set()
        #: Package subroutines of other files (``pkg.name`` -> its declarations)
        #: a process may call (#284, #576), parsed on first use.
        self._extern_tasks: Mapping[str, str | Sequence[PackageTask]] = extern_tasks or {}
        self._extern_subs: dict[str, list[tuple[_Subroutine, Branches]]] = {}
        self._extern_trees: list[Any] = []
        #: The declarations in them, by node id.
        self._extern_ids: set[int] = set()
        #: :meth:`_imports_inside`, by node id.
        self._inner_imports: dict[int, tuple[dict[str, set[_Import]], set[_Import]]] = {}
        #: Declarations parsed again (by node id), whose rows are not this file's.
        self._foreign: set[int] = set()
        #: This file's package subroutines by ``pkg.name`` (#284).
        self._pkg_subs: dict[str, list[_Subroutine]] | None = None
        #: The packages the current design unit imports, each with the `ifdef
        #: branches of the import: by name for an explicit ``import p::t``, and
        #: the wildcard ones (#284).
        self._imports: tuple[dict[str, set[_Import]], set[_Import]] = ({}, set())
        #: What a call means, by call node id, and the other files' package
        #: subroutines (``pkg.name``) looked up for it (#576).
        self._resolved: dict[int, tuple[list[_Callee], frozenset[str]]] = {}
        #: The same for the bodies of :meth:`_unit_scope`.
        self._resolved_outside: dict[int, tuple[list[_Callee], frozenset[str]]] = {}
        #: Those looked up since the process or subroutine being read began.
        self._wanted: set[str] = set()
        #: The clocking blocks looked up for the event of the process being read (#721).
        self._event_wanted: set[str] = set()
        #: This file's clocking blocks, by design unit and name.
        self._blocks_here: dict[str, dict[str, list[TSNode]]] | None = None
        #: Those looked up for the expressions of the current design unit (#704).
        self._unit_wanted: set[str] = set()
        #: Unit -> each call through a path whose unit this file does not hold (#721),
        #: with the names of that unit: none for one through several instances.
        self._outer_calls: dict[str, dict[str, list[str]]] = {}
        #: Unit -> the names in an index of a path that are no constants of the unit (#727).
        self._index_locals: dict[str, set[str]] = {}
        self._held_instances: dict[int, tuple[TSNode, list[_Instance]]] = {}
        #: Design unit of this file -> its subroutines, as calls from outside see them.
        self._units_here: dict[str, dict[str, list[_Subroutine]]] | None = None
        self._bound: dict[tuple[int, str], _Subroutine] = {}
        #: The variables declared outside of any unit and package (``$unit``, #704).
        self._file_nets: frozenset[str] = frozenset()
        #: The parameters and enum members of the current design unit, and
        #: :meth:`_packages_here`.
        self._unit_constants: frozenset[str] = frozenset()
        self._packages: dict[str, tuple[frozenset[str], bool]] | None = None
        #: Per generate scope (by its byte span): its generate constructs'
        #: start bytes, in order, and the names it declares (#393).
        self._genblk_scopes: dict[tuple[int, int], tuple[list[int], frozenset[str]]] = {}
        #: The number of each generate block met so far in the unit that starts
        #: at a byte, by its extent (:meth:`_add_scope`, #476).
        self._block_numbers: dict[int, dict[tuple[int, int], int]] = defaultdict(dict)
        #: The ``bind`` being walked: the attrs of the BINDS ref of its instances (#578).
        self._bind: dict[str, Any] | None = None
        #: What :meth:`note_repeated` leaves out, by node id.
        self._repeated: set[int] = set()
        #: :meth:`_as_expression` by text (#569).
        self._expressions: dict[tuple[int, str], TSNode | None] = {}

    def _text(self, node: TSNode) -> str:
        # A node may come from a package task parsed from another file's
        # ``inline_source`` (#284), so read its own tree's text.
        text = node.text
        return "" if text is None else _decoded(text)

    def _text_before(self, inner: TSNode, outer: TSNode) -> str:
        """The text of *outer* up to *inner*, a node in it."""
        return _decoded((outer.text or b"")[: inner.start_byte - outer.start_byte])

    # -- small helpers -------------------------------------------------------

    def _origin(self, node: TSNode) -> LineOrigin:
        return self._origin_at(node.start_point[0])

    def _origin_at(self, row: int) -> LineOrigin:
        if not self.line_map:
            return LineOrigin(file=self.relpath, line=row + 1)
        return self.line_map[min(row, len(self.line_map) - 1)]

    def _column(self, node: TSNode) -> int:
        """The source column (1-based, in characters) *node* starts at; that of
        the outermost macro use for text a macro stands for (#435)."""
        return self._origin(node).source_column(self._output_column(node)) + 1

    def _branches(self, node: TSNode) -> tuple[BranchTest, ...]:
        """What the `` `ifdef `` branches *node* starts in depend on (#488)."""
        origin = self._origin(node)
        if origin.columns is None:
            return origin.branches
        return origin.branches_at(self._output_column(node))

    def _own_branches(self, node: TSNode, outer: Sequence[BranchTest]) -> list[list[Any]]:
        """:meth:`_branches` of *node* inside code of the branches *outer*, as
        an attr holds them (#579)."""
        return stored_branches(own_branches(outer, self._branches(node)))

    def _output_column(self, node: TSNode) -> int:
        """The column of the preprocessor's output *node* starts at."""
        row, offset = node.start_point
        before = self.source[node.start_byte - offset : node.start_byte].decode(errors="replace")
        if self._parsed_lines is None:
            self._parsed_lines = self._parsed_text.split("\n")
        return original_column(self._parsed_lines[row], before)

    def _span(self, node: TSNode) -> tuple[int, int]:
        if self.line_map is None:
            return _line_span(node)
        start = self._origin(node)
        end = self._origin_at(node.end_point[0])
        if end.file != start.file:  # straddles an include boundary
            return (start.line, start.line)
        return (start.line, max(start.line, end.line))

    def _ref_confidence(self, node: TSNode) -> float:
        return CONFIDENCE_AMBIGUOUS if self._origin(node).ambiguous else CONFIDENCE_RESOLVED

    def _find_first(self, node: TSNode, type_: str, max_depth: int = 3) -> TSNode | None:
        if max_depth < 0:
            return None
        for child in node.children:
            if child.type == type_:
                return child
            found = self._find_first(child, type_, max_depth - 1)
            if found is not None:
                return found
        return None

    def _identifier(self, node: TSNode) -> str:
        ident = self._child(node, *_IDENTIFIER_TYPES)
        return self._text(ident) if ident is not None else ""

    def _new_node(self, kind: NodeKind, name: str, ts_node: TSNode, **attrs: object) -> Node:
        """Create a node in the current scope and emit its DECLARES edge."""
        origin = self._origin(ts_node)
        qualified = self.scope.child_path(name)
        # Only source positions: a row or column of the preprocessed text moves
        # with edits to other files (#435).
        node_id = unique_node_id(
            decl_node_id(origin.file, kind, qualified),
            self._used_ids,
            origin.line,
            lambda: self._column(ts_node),
        )
        if origin.ambiguous:
            attrs["conditional"] = True
        if kind in SCOPED_KINDS:
            self._add_scope(ts_node, attrs)
            if attrs.get("blocks") and kind is NodeKind.SIGNAL:
                attrs["branch_only"] = self._branches_in_block(ts_node) or None
            elif attrs.get("blocks") or kind in (NodeKind.PROCESS, NodeKind.INSTANCE):  # #689
                attrs["in_branches"] = self._own_branches(ts_node, self.scope.branches) or None
        node = Node(
            id=node_id,
            kind=kind,
            name=name,
            qualified_name=qualified,
            file=origin.file,
            line_span=self._span(ts_node),
            language=self.language,
            attrs={k: v for k, v in attrs.items() if v is not None},
        )
        self.ir.nodes.append(node)
        if self._bind is not None:  # the link knows what declares it
            target = str(self._bind["target"])
            self._dataflow_ref(EdgeKind.BINDS, node.id, target, ts_node, **self._bind)
            return node
        # A file-scope declaration spliced from a header belongs to the
        # header's FILE node, not the including unit's. Emit a minimal FILE
        # node for the header so the IR stands alone even when the
        # preprocessor's include-event stub is absent; the linker keeps the
        # richer node by first occurrence.
        src = self.scope.node_id
        if len(self.scopes) == 1 and origin.file != self.relpath:
            src = file_node_id(origin.file)
            if src not in self._header_file_ids:
                self._header_file_ids.add(src)
                self.ir.nodes.append(
                    Node(
                        id=src,
                        kind=NodeKind.FILE,
                        name=origin.file.rsplit("/", 1)[-1],
                        qualified_name=origin.file,
                        file=origin.file,
                        language=self.language,
                    )
                )
        self.ir.local_edges.append(
            Edge(
                src=src,
                dst=node.id,
                kind=EdgeKind.DECLARES,
                confidence=(CONFIDENCE_AMBIGUOUS if origin.ambiguous else CONFIDENCE_RESOLVED),
            )
        )
        return node

    # -- traversal -----------------------------------------------------------

    def _record_parse_error(self, node: TSNode) -> None:
        origin = self._origin(node)
        if node.is_missing:
            message = f"missing `{node.type}`"
        else:
            message = f"syntax error near `{error_snippet(self._text(node))}`"
        first, last = node.start_point[0], node.end_point[0]
        if last > first and node.end_point[1] == 0:  # it ends with a line break
            last -= 1
        self.ir.record_parse_error(f"{origin.file}:{origin.line}: {message}", rows=(first, last))

    def visit(self, node: TSNode) -> None:
        if node.id not in self._repeated:
            super().visit(node)

    def note_repeated(self, root: TSNode) -> None:
        """Leave out what the text holds twice because a header is included twice, in a
        skipped `` `ifdef `` branch and elsewhere (#537): a design unit, package or class
        of the same place and with the same text as another. That of selected code stays,
        or else the first. Two of selected code both stay."""
        copies: defaultdict[tuple[str, int, int, str], list[TSNode]] = defaultdict(list)
        for node in root.children:
            if node.type not in _REPEATED_TYPES:
                continue
            origin = self._origin(node)
            if origin.file != self.relpath:
                place = (origin.file, origin.line, self._column(node), self._text(node))
                copies[place].append(node)
        for nodes in copies.values():
            skipped = [node for node in nodes if self._origin(node).ambiguous]
            if len(skipped) == len(nodes):
                del skipped[0]
            self._repeated.update(node.id for node in skipped)

    def _visit_in_scope(self, node: TSNode, scope_node: Node) -> None:
        self.scopes.append(
            _Scope(
                node_id=scope_node.id,
                path=scope_node.qualified_name,
                branches=self._branches(node),
                kind=scope_node.kind,
            )
        )
        try:
            self._visit_children(node)
            self._note_port_branches(scope_node)
        finally:
            self.scopes.pop()

    def _in_dataflow_scope(self) -> bool:
        return self.scope.kind in _DATAFLOW_SCOPE_KINDS

    # -- design units ----------------------------------------------------------

    def _on_design_unit(self, node: TSNode) -> None:
        kind = {
            "module_declaration": NodeKind.MODULE,
            "interface_declaration": NodeKind.INTERFACE,
            "program_declaration": NodeKind.PROGRAM,
        }[node.type]
        header = self._child(node, *_HEADER_TYPES) or node
        name = self._identifier(header)
        if not name:
            self._visit_children(node)
            return
        attrs: dict[str, object] = {}
        keyword = self._child(header, "module_keyword")
        if keyword is not None and self._text(keyword) == "macromodule":
            attrs["is_macromodule"] = True
        unit = self._new_node(kind, name, node, **attrs)
        saved = self._unit_subs, self._unit_names, self._imports, self._copies
        block_nets, unit_name = self._block_nets, self._unit_name
        self._unit_name = name
        self._unit_subs = self._unit_subroutines(node)
        self._unit_names, self._block_nets = self._unit_signal_names(node)
        self._imports = self._unit_imports(node)
        file_nets, self._file_nets = self._file_nets, self._file_variables(node)
        constants, self._unit_constants = self._unit_constants, self._constants_of(node)
        if self._packages is None:
            self._packages = self._packages_here(node)
        unit_wanted, self._unit_wanted = self._unit_wanted, set()
        self._copies = UnitCopies()
        self._record_unseen(unit, node)
        first = len(self.ir.nodes)
        try:
            self._visit_in_scope(node, unit)
            self._copies.record(self._declared_ranges(self.ir.nodes[first:]))
            if node.has_error and any("blocks" in n.attrs for n in self.ir.nodes[first:]):
                # What is behind a syntax error may be in another block than it
                # seems: names are not looked up by block in this unit (#476).
                unit.attrs["blocks_unsure"] = True
            if self._unit_wanted:
                unit.attrs["task_calls"] = sorted(self._unit_wanted)
        finally:
            self._file_nets, self._unit_wanted = file_nets, unit_wanted
            self._unit_constants = constants
            self._unit_subs, self._unit_names, self._imports, self._copies = saved
            self._block_nets, self._unit_name = block_nets, unit_name

    @staticmethod
    def _declared_ranges(nodes: Sequence[Node]) -> Declared:
        """The bits of each net among *nodes*, by its name and its generate
        blocks; ``None`` where not known, or where two such nets differ."""
        out: dict[tuple[str, tuple[int, ...]], tuple[int, int] | None] = {}
        for node in nodes:
            if node.kind in (NodeKind.PORT, NodeKind.SIGNAL):
                attrs = node.attrs
                bits = declared_range(
                    str(attrs.get("type_text") or ""), str(attrs.get("unpacked_dims") or "")
                )
                key = (node.name, tuple(attrs.get("blocks") or ()))
                out[key] = bits if out.get(key, bits) == bits else None
        return out

    def _note_copies(
        self,
        proc: Node,
        assignments: list[TSNode],
        clocked: bool,
        locals_: set[str],
        inlines: Iterable[_Inline] = (),
    ) -> None:
        """Tell :attr:`_copies` what the *assignments* of *proc* copy, and
        those of the tasks it inlines (#621)."""
        noted = self._copies.process(proc, clocked, locals_)

        def texts(assignment: TSNode) -> tuple[str, str] | None:
            lvalue = self._target(assignment)
            if lvalue is not None and assignment.type == "inc_or_dec_expression":
                return self._text(lvalue), f"{self._text(lvalue)} + 1"
            value = self._child(assignment, "expression")
            if lvalue is None or value is None:
                return None
            return self._text(lvalue), self._text(value)

        noted.copies.extend(filter(None, map(texts, assignments)))
        for inline in inlines:
            written = self._assignments(inline.body)
            own = {*inline.rename, *inline.locals_}
            for pair in filter(None, map(texts, written)):
                if own.isdisjoint(_WORD_RE.findall(" ".join(pair))):
                    noted.copies.append(pair)
                else:
                    noted.task_copy(*pair, inline.rename)

    def _on_primitive(self, node: TSNode) -> None:
        """A user-defined primitive (#629): a PRIMITIVE node with its ``ports``,
        the output first, and the ``behaviour`` of its table
        (:func:`~hdl_kgraph.parser.primitives.behaviour_of`). The link makes a
        PROCESS of each instance of it (:mod:`hdl_kgraph.graph.primitives`)."""
        self._count_subtree_errors(node)
        header = self._child(node, "udp_ansi_declaration", "udp_nonansi_declaration")
        table = _TABLE_RE.findall(_plain_code(self._text(node)))
        if header is None or not (name := self._identifier(header)) or not table:
            return  # `extern primitive`, or broken
        listed = self._child(header, "udp_declaration_port_list", "udp_port_list") or header
        names: list[TSNode] = []
        for item in listed.children:
            for part in item.children or [item]:
                if part.type != "attribute_instance":
                    self._find_all(part, frozenset(_IDENTIFIER_TYPES), names)
        ports = [self._text(ident) for ident in names]
        # In both-branches mode there may be a table per `ifdef branch.
        behaviours = {behaviour_of(text, len(ports) - 1) for text in table}
        behaviour = merged_behaviour(behaviours, len(ports) - 1)
        self._new_node(
            NodeKind.PRIMITIVE,
            name,
            node,
            ports=[
                {"name": port, "direction": "input" if at else "output"}
                for at, port in enumerate(ports)
            ],
            behaviour=behaviour.stored(),
        )
        if behaviour.kind == UNKNOWN:
            origin = self._origin(node)
            self.ir.warnings.append(
                f"{origin.file}:{origin.line}: the clock of primitive {name} cannot be told "
                "from its table; its output is followed as logic of all its inputs, "
                "its state is not"
            )

    def _record_unseen(self, unit: Node, node: TSNode) -> None:
        """Record on the design unit *unit* what its text reads that no edge
        shows (#548):

        * ``member_names``: the ends of its hierarchical references (``u.q``),
          whichever module they are of;
        * ``block_names``: the labels of its blocks, each of which may stand
          before the name of a net of the unit;
        * ``unseen_reads``: ``{by: [names]}``, the nets of the unit read in a
          construct that is no process, assignment or connection of the graph.
          *by* is ``""``, or the name (a function, a named block, a modport
          port) that has to be among some ``member_names`` for a reader outside.
        """
        code = _plain_code(self._text(node))
        for key, held in (
            ("member_names", _member_names(code)),
            ("block_names", {(a or b).lstrip(_ESCAPE) for a, b in _BLOCK_RE.findall(code)}),
        ):
            if held:
                unit.attrs[key] = sorted(held)
        found: dict[str, set[str]] = {}

        def names(region: TSNode) -> set[str]:
            idents: list[TSNode] = []
            self._find_all(region, frozenset(_IDENTIFIER_TYPES), idents)
            return {self._text(ident) for ident in idents}

        def note(by: str, read: Iterable[str]) -> None:
            found.setdefault(by, set()).update(self._unit_names.intersection(read))

        def walk(at: TSNode) -> None:
            for child in at.children:
                kind = child.type
                if kind in _UNIT_DECL_TYPES or kind == "package_declaration":
                    continue
                if kind in _UNSEEN_TYPES:
                    note("", names(child))
                    continue
                if kind in ("initial_construct", "final_construct"):
                    note("", self._procedural_reads(child))
                elif kind == "modport_simple_port":
                    note(self._identifier(child), names(child))
                elif kind in ("seq_block", "par_block") and self._child(
                    child, "block_item_declaration"
                ):
                    holder = child.parent.parent if child.parent is not None else None
                    label = self._identifier(child) or (
                        self._identifier(holder) if holder is not None else ""
                    )
                    if label:
                        note(label, names(child))
                walk(child)

        walk(node)
        for sub in (sub for subs in self._unit_subs.values() for sub in subs):
            note(sub.name, self._sub_effects(sub).reads)
        unseen = {by: sorted(read) for by, read in sorted(found.items()) if read}
        if unseen:
            unit.attrs["unseen_reads"] = unseen

    def _procedural_reads(self, region: TSNode) -> set[str]:
        """The names *region* reads, not those it only assigns."""
        _roots, written = self._only_written(self._assignments(region))
        idents: list[TSNode] = []
        self._collect_signal_idents(region, idents)
        return {self._hier_root(n) for n in idents if n.id not in written}

    def record_file_members(self, root: TSNode) -> None:
        """``member_names`` of what the file holds outside its modules,
        interfaces and programs (packages, classes, tasks, code that did not
        parse), on the first declaration of the file itself. Its FILE node, if
        there is none: a header's may come from the file that includes it."""
        for unit in self.ir.nodes:
            if unit.kind in _DATAFLOW_SCOPE_KINDS and unit.name in self._outer_calls:
                unit.attrs["outer_calls"] = dict(sorted(self._outer_calls[unit.name].items()))
            if unit.kind in _DATAFLOW_SCOPE_KINDS and unit.name in self._index_locals:
                unit.attrs["index_locals"] = sorted(self._index_locals[unit.name])
        members: set[str] = set()
        for child in root.children:
            if child.type not in _UNIT_DECL_TYPES or child.type == "bind_directive":
                members |= _member_names(_plain_code(self._text(child)))
        if members:
            own = [n for n in self.ir.nodes if n.file == self.relpath]
            holder = next((n for n in own if n.kind is not NodeKind.FILE), own[0])
            holder.attrs["member_names"] = sorted(
                members.union(holder.attrs.get("member_names", ()))
            )

    def _on_package(self, node: TSNode) -> None:
        name = self._identifier(node)
        if not name:
            self._visit_children(node)
            return
        pkg = self._new_node(NodeKind.PACKAGE, name, node)
        self._visit_in_scope(node, pkg)

    def _on_class(self, node: TSNode) -> None:
        name = self._identifier(node)
        if not name:
            self._visit_children(node)
            return
        is_virtual = self._child(node, "virtual") is not None
        cls = self._new_node(NodeKind.CLASS, name, node, is_virtual=is_virtual or None)
        if self._child(node, "extends") is not None:
            base = self._child(node, "class_type")
            if base is not None:
                self._record_extends(cls, base)
        self._visit_in_scope(node, cls)

    def _record_extends(self, cls: Node, base: TSNode) -> None:
        text = self._text(base)
        param_args = None
        if "#" in text:
            text, _, args = text.partition("#")
            param_args = "#" + args.strip()
        package = None
        if "::" in text:
            package, _, text = text.rpartition("::")
        self.ir.unresolved_refs.append(
            UnresolvedRef(
                edge_kind=EdgeKind.EXTENDS,
                src_id=cls.id,
                target_name=text.strip(),
                line_span=self._span(base),
                attrs={"package": package, "param_args_text": param_args},
                confidence=self._ref_confidence(base),
            )
        )

    # -- ports and parameters ----------------------------------------------------

    def _on_ansi_port(self, node: TSNode) -> None:
        name = ""
        name_node: TSNode | None = None
        for child in reversed(node.children):
            if child.type in _IDENTIFIER_TYPES:
                name_node = child
                name = self._text(child)
                break
        if not name or name_node is None:
            return
        direction_node = self._find_first(node, "port_direction")
        direction = self._text(direction_node) if direction_node is not None else ""
        type_node = self._child(
            node, "net_port_header", "variable_port_header", "interface_port_header"
        )
        type_text = self._text(type_node) if type_node is not None else ""
        # `output reg [7:0] y, q`: a port with neither direction nor type has
        # those of the previous one, but not its unpacked dimensions, which
        # belong to the name (LRM 23.2.2.3, #482). One with a type, or a
        # `.name(expr)` port, continues at most the direction.
        bare = not direction and not type_text and self._child(node, ".") is None
        own_direction = bool(direction)
        bus = type_node is not None and type_node.type == "interface_port_header"
        if not own_direction:
            direction, previous_type, previous_bus = self._previous_port(node)
            if bare:
                type_text, bus = previous_type, previous_bus
        self.scope.port_headers.append(
            _PortHeader(self._branches(node), direction, type_text, own_direction, not bare, bus)
        )
        direction = "" if bus else direction
        # ``bif b`` behind an ``output``: the link knows whether ``bif`` is an interface.
        named = _WORD_RE.fullmatch(type_text) is not None and type_text not in _BUILT_IN_TYPES
        inherited = direction if named and not own_direction else ""
        unpacked = "".join(self._text(d) for d in self._children(node, *_UNPACKED_DIMS))
        conditional = self._origin(node).ambiguous
        declared = _PortDecl(
            origin="header",
            conditional=conditional,
            direction=direction,
            type_text=type_text,
            unpacked_dims=unpacked,
        )
        skipped: list[_PortDecl] = []
        prior = self.scope.ports.get(name)
        if prior is not None:
            decls = self.scope.port_decls.get(name, [])
            if self._replaces_port(name, node):
                skipped = decls
            elif conditional and not prior.attrs.get("conditional"):
                decls.append(declared)  # the skipped copy gives way
                self._add_copy(prior, node, kept=False)
                self._mark_other_type(prior, decls)
                return
        port = self._new_port(
            name,
            node,
            direction=direction or None,
            type_text=type_text or None,
            unpacked_dims=unpacked or None,
            inherited_direction=inherited or None,
        )
        self.scope.port_decls[name] = [*skipped, declared]
        self._mark_other_type(port, self.scope.port_decls[name])

    @staticmethod
    def _mark_other_type(port: Node, decls: list[_PortDecl]) -> None:
        """Mark *port* (``other_type``) when a skipped `` `ifdef `` branch
        declares it with another type than the one it is stored with: one
        element of it is then not taken for one bit (#548)."""
        kept = [d for d in decls if not d.conditional]
        skipped = [d for d in decls if d.conditional]
        if kept:
            other = _declared_type(skipped)
            differs = any(other) and other != _declared_type(kept)
        else:
            differs = len({(d.origin, d.type_text, d.unpacked_dims) for d in skipped}) > len(
                {d.origin for d in skipped}
            )
        if differs:
            port.attrs["other_type"] = True
        else:
            port.attrs.pop("other_type", None)

    def _previous_port(self, node: TSNode) -> tuple[str, str, bool]:
        """The direction and type that the ANSI port at *node* continues, and whether
        that type is an interface, as the compile that reads *node* has them (#488): an
        unconditional port continues no port of a branch that compile skips, one in a
        skipped branch no port of another branch of the chain."""
        here = self._branches(node)
        headers = self.scope.port_headers
        type_text: str | None = None
        bus = False
        for header in reversed(headers):
            same = header.branches == here
            if not same and not (header.own_type and same_compile(here, header.branches)):
                continue
            if type_text is None:
                type_text, bus = header.type_text, header.bus
            if same or header.own_direction:
                return header.direction, type_text, bus
        if type_text is None and headers:
            # Such a list has no first port without the macros of its branches:
            # it is only compiled with them.
            return headers[-1].direction, headers[-1].type_text, headers[-1].bus
        return "", type_text or "", bus

    def _drop_node(self, node: Node) -> None:
        """Take back a declaration's node and its DECLARES edge."""
        self.ir.nodes.remove(node)
        self.ir.local_edges[:] = [
            e for e in self.ir.local_edges if not (e.dst == node.id and e.kind is EdgeKind.DECLARES)
        ]
        self._used_ids.discard(node.id)

    def _new_port(self, name: str, node: TSNode, **attrs: object) -> Node:
        """The PORT *name* at the next index of the current scope."""
        port = self._new_node(NodeKind.PORT, name, node, **attrs, index=self.scope.port_index)
        for copy in self.scope.port_copies:
            if copy.port.name == name and copy.port not in self.scope.port_nodes:
                copy.port = port  # it was taken back for this one
        self._add_copy(port, node, kept=True)
        self.scope.port_index += 1
        self.scope.ports[name] = port
        self.scope.port_nodes.append(port)
        return port

    def _add_copy(self, port: Node, node: TSNode, kept: bool) -> None:
        here = self._own_branches(node, self.scope.branches)
        self.scope.port_copies.append(_PortCopy(port, here, kept))

    def _note_port_branches(self, unit: Node) -> None:
        """Record on *unit* the `` `ifdef `` branches that declare each of its ports
        (``port_branches``, #579): ``[index, copies]`` with one ``[tests, place]`` per
        copy, none for a port that every compile has. The place of the copy the node
        is made from is its ``index``; that of another one is ``[index, n]``, the n-th
        in front of that index."""
        copies: dict[str, list[list[Any]]] = {}
        index = self.scope.port_index
        for n, copy in reversed(list(enumerate(self.scope.port_copies))):
            if copy.kept:
                index = copy.port.attrs["index"]
            copies.setdefault(copy.port.id, []).insert(
                0, [copy.branches, index if copy.kept else [index, n]]
            )
        branched = [
            [port.attrs["index"], copies[port.id]]
            for port in self.scope.port_nodes
            if all(tests for tests, _place in copies[port.id])
        ]
        if branched:
            unit.attrs["port_branches"] = branched

    def _replaces_port(self, name: str, node: TSNode) -> bool:
        """Whether the copy of port *name* at *node* replaces the ones before
        it, which are then taken back (#408, #444).

        An `` `ifdef `` port list whose branches all declare *name* yields
        one copy per branch in both-branches mode. Those from the branches a
        compile without defines skips (``conditional``) give way to the
        other, and the later ports keep the indices that compile gives them.
        Skipped copies only, or two plain ones (a real duplicate), do not."""
        copies = [port for port in self.scope.port_nodes if port.name == name]
        if self._origin(node).ambiguous or not all(p.attrs.get("conditional") for p in copies):
            return False
        for held in self.scope.port_copies:
            held.kept = held.kept and held.port not in copies
        for copy in copies:
            self._drop_node(copy)
            self.scope.port_nodes.remove(copy)
            for port in self.scope.port_nodes:
                if port.attrs["index"] > copy.attrs["index"]:
                    port.attrs["index"] -= 1
            self.scope.port_index -= 1
        return True

    def _on_nonansi_port(self, node: TSNode) -> None:
        # `port` inside a non-ANSI header's list_of_ports: name + index now;
        # direction and type are back-filled by the body's declarations.
        name = self._identifier(node) or self._text(node).strip()
        if not name:
            return
        if name in self.scope.ports and not self._replaces_port(name, node):
            self._add_copy(self.scope.ports[name], node, kept=False)
            return
        self._new_port(name, node)

    def _on_port_declaration(self, node: TSNode) -> None:
        decl = self._child(
            node,
            "input_declaration",
            "output_declaration",
            "inout_declaration",
            "interface_port_declaration",
        )
        if decl is None:
            return
        direction = decl.type.split("_", 1)[0]  # input | output | inout
        names = self._child(decl, *_PORT_NAME_LISTS, "list_of_interface_identifiers")
        if names is None:
            return
        type_text, net_type = self._port_type(decl)
        if direction == "interface":  # ``bif.m b;`` has none
            direction = ""
            type_text = "".join(
                self._text(c) for c in decl.children if c.end_byte <= names.start_byte
            )
        for ident in self._children(names, *_IDENTIFIER_TYPES):
            name = self._text(ident)
            unpacked = ""
            dim = ident.next_named_sibling
            while dim is not None and dim.type in _UNPACKED_DIMS:
                unpacked += self._text(dim)
                dim = dim.next_named_sibling
            port = self.scope.ports.get(name)
            # A listed port keeps the header's copy, whichever branch this is.
            if port is None or (name in self.scope.body_ports and self._replaces_port(name, node)):
                port = self._new_port(name, node, direction=direction)
                self.scope.body_ports.add(name)
            self.scope.port_decls.setdefault(name, []).append(
                _PortDecl(
                    origin="port",
                    # `input a, `ifdef X d, `endif b;`: a name of a skipped branch
                    conditional=self._origin(node).ambiguous or self._origin(ident).ambiguous,
                    direction=direction,
                    type_text=type_text,
                    net_type=net_type,
                    unpacked_dims=unpacked,
                )
            )
            # A net or variable declaration that came first (`reg q; output q;`)
            # of a name the header does not list made a SIGNAL: take it back.
            kept: list[tuple[Node, _PortDecl]] = []
            for signal, declared in self.scope.signals.pop(name, ()):
                if self._redeclares(port, declared):
                    self._drop_node(signal)
                    self.scope.port_decls[name].append(declared)
                else:
                    kept.append((signal, declared))
            if kept:
                self.scope.signals[name] = kept
            self._type_port(name)

    def _port_type(self, decl: TSNode) -> tuple[str, str]:
        """``(type text, net type)`` of a non-ANSI ``input_declaration`` /
        ``output_declaration`` / ``inout_declaration``, split as a SIGNAL's
        are (``output wire [3:0] q;`` -> ``("[3:0]", "wire")``)."""
        port_type = self._child(decl, "net_port_type", "variable_port_type")
        if port_type is None:
            return "", ""
        net_type = self._child(port_type, "net_type")
        skip = ("net_type", "var")
        text = " ".join(self._text(c) for c in port_type.children if c.type not in skip)
        return text, self._text(net_type) if net_type is not None else ""

    @staticmethod
    def _redeclares(port: Node, declared: _PortDecl) -> bool:
        """Whether *declared*, of *port*'s name and scope, is the same object.

        Not when only *port* comes from a branch a compile without defines
        skips: that compile has a plain net of the name and no port, so the
        net keeps its own (unconditional) node."""
        return declared.conditional or not port.attrs.get("conditional")

    def _type_port(self, name: str) -> None:
        """Set the direction and type attrs of port *name* from its
        declarations so far, whatever their order (#450). A declaration from a
        skipped branch (``conditional``) counts only when no other one is left
        (#444). Of several directions the last counts."""
        every = self.scope.port_decls[name]
        decls = [d for d in every if not d.conditional] or every
        _header, port, body = _by_origin(decls)
        type_text, unpacked = _declared_type(decls)
        attrs: dict[str, object] = {
            "direction": next((d.direction for d in reversed(decls) if d.direction), None),
            "type_text": type_text,
            "net_type": body.net_type or port.net_type,
            "unpacked_dims": unpacked,
            "is_net": body.is_net,
            "attributes": body.attributes,
        }
        node = self.scope.ports[name]
        for key, value in attrs.items():
            if value is None or value == "":
                node.attrs.pop(key, None)
            else:
                node.attrs[key] = value
        self._mark_other_type(node, every)

    def _on_parameter_port_list(self, node: TSNode) -> None:
        """``#(parameter int A = 1, int K = 0, type T = logic)``. A declaration without
        ``parameter`` or ``localparam`` is of the kind of the one before it, the first a
        parameter (IEEE 1800 §6.20.1, #586)."""
        is_localparam = False
        for child in node.children:
            held = child.named_children if child.type == "parameter_port_declaration" else [child]
            first = held[0] if held else child
            if first.type in ("parameter_declaration", "local_parameter_declaration"):
                is_localparam = first.type == "local_parameter_declaration"
                self.visit(first)
            elif first.type == "type_parameter_declaration":
                self._count_subtree_errors(child)
                self._on_type_parameters(first, is_localparam)
            elif held[-1:] and held[-1].type == "list_of_param_assignments":
                self._count_subtree_errors(child)
                self._on_parameters(held[-1], is_localparam)
            else:
                self.visit(child)

    def _on_parameter_declaration(self, node: TSNode) -> None:
        self._count_subtree_errors(node)
        types = self._child(node, "type_parameter_declaration")
        is_localparam = node.type == "local_parameter_declaration"
        if types is not None:
            self._on_type_parameters(types, is_localparam)
        assignments = self._child(node, "list_of_param_assignments", "list_of_type_assignments")
        if assignments is not None:
            self._on_parameters(assignments, is_localparam)

    def _on_parameters(self, assignments: TSNode, is_localparam: bool) -> None:
        for assignment in self._children(assignments, "param_assignment", "type_assignment"):
            if name := self._identifier(assignment):
                self._parameter(assignment, name, is_localparam)

    def _parameter(
        self, assignment: TSNode, name: str, is_localparam: bool, is_type: bool = False
    ) -> None:
        default = self._child(assignment, "data_type" if is_type else "constant_param_expression")
        index = None
        here = self._own_branches(assignment, self.scope.branches)
        if not is_localparam:
            index = self.scope.param_index
            self.scope.param_index += 1
        self._new_node(
            NodeKind.PARAMETER,
            name,
            assignment,
            is_localparam=is_localparam,
            is_type=is_type or None,
            default=self._text(default) if default is not None else None,
            index=index,
            branches=[[here, index]] if index is not None and here else None,
        )

    # -- typedefs ------------------------------------------------------------------

    def _on_type_declaration(self, node: TSNode) -> None:
        self._count_subtree_errors(node)
        name = self._identifier(node)
        if not name:
            return
        data_type = self._child(node, "data_type")
        kind = NodeKind.TYPEDEF
        fields = members = None
        if data_type is not None:
            if self._child(data_type, "enum") is not None:
                kind = NodeKind.ENUM
            elif (keyword := self._child(data_type, "struct_union")) is not None:
                kind = NodeKind.STRUCT
                if self._text(keyword).strip() == "struct":
                    fields, members = "struct", self._members_of(data_type)
        # What it names, for the width of one element of a variable (#548).
        typed = data_type if kind is NodeKind.TYPEDEF else None
        dims = "".join(self._text(d) for d in self._children(node, *_UNPACKED_DIMS))
        type_node = self._new_node(
            kind,
            name,
            node,
            type_text=self._text(typed) if typed is not None else None,
            unpacked_dims=(dims or None) if typed is not None else None,
            # Its members are apart, unlike those of a union (#632).
            fields=fields,
            members=members,
        )
        if kind is NodeKind.ENUM and data_type is not None:
            self.scopes.append(_Scope(node_id=type_node.id, path=type_node.qualified_name))
            try:
                base: str | None = ""
                step = 0
                for member in self._children(data_type, "enum_name_declaration"):
                    member_name = self._identifier(member)
                    given = self._child(member, "constant_expression")
                    if given is not None:
                        base, step = self._text(given), 0
                    if self._child(member, "[") is not None:  # ``K[3]`` stands for several
                        base = None
                    value = base and (f"({base}) + {step}" if step else base)
                    if member_name:
                        self._new_node(
                            NodeKind.ENUM_MEMBER,
                            member_name,
                            member,
                            default=str(step) if value == "" else value,
                        )
                    step += 1
            finally:
                self.scopes.pop()

    def _members_of(self, data_type: TSNode) -> list[list[Any]]:
        """``[name, type, unpacked dimensions]`` of each member of a ``struct``, in the order
        of the text: the last one has the lowest bits (#765). With its own members for one
        that is a ``struct`` without a name."""
        out: list[list[Any]] = []
        for member in self._children(data_type, "struct_union_member"):
            held = self._child(member, "data_type_or_void")
            names = self._child(member, "list_of_variable_decl_assignments")
            for one in self._children(names, "variable_decl_assignment") if names else ():
                dims = "".join(self._text(d) for d in self._children(one, *_UNPACKED_DIMS))
                entry: list[Any] = [self._identifier(one) or "", "", dims]
                if held is not None:
                    entry[1] = self._text(held)
                    if inner := self._members_in_place(held):
                        entry.append(inner)
                out.append(entry)
        return out

    def _members_in_place(self, type_node: TSNode | None) -> list[list[Any]] | None:
        """:meth:`_members_of` the ``struct`` that the type *type_node* declares itself, one
        without a ``typedef`` (#664); ``None`` for any other type."""
        while type_node is not None and type_node.type != "data_type":
            type_node = next((c for c in type_node.children if c.is_named), None)
        keyword = self._child(type_node, "struct_union") if type_node is not None else None
        if type_node is None or keyword is None or self._text(keyword).strip() != "struct":
            return None
        return self._members_of(type_node)

    def _on_type_parameters(self, node: TSNode, is_localparam: bool = False) -> None:
        """``parameter type b_t = logic``: parameters like others, at a place among
        them (#586). The names are noted on the unit, too, as what a variable of that
        type is, no typedef says (#548)."""
        found: list[TSNode] = []
        self._find_all(node, frozenset({"type_assignment"}), found)
        names = {name for name in map(self._identifier, found) if name}
        for assignment in found:
            if name := self._identifier(assignment):
                self._parameter(assignment, name, is_localparam, is_type=True)
        for unit in self._scope_nodes():
            unit.attrs["type_parameters"] = sorted(
                names.union(unit.attrs.get("type_parameters", ()))
            )

    def _on_defparam(self, node: TSNode) -> None:
        """``defparam u.K = 3;``: the override itself is not modelled, so the
        unit is marked: no parameter's value is certain (#548)."""
        self._count_subtree_errors(node)
        for unit in self._scope_nodes():
            unit.attrs["defparam"] = True

    def _scope_nodes(self) -> list[Node]:
        """The node of the scope being walked (none at file scope)."""
        return [n for n in self.ir.nodes if n.id == self.scope.node_id and len(self.scopes) > 1]

    # -- functions and tasks ----------------------------------------------------------

    def _on_function(self, node: TSNode) -> None:
        body = self._child(node, "function_body_declaration")
        name = self._identifier(body) if body is not None else ""
        if not name:
            return
        fn = self._new_node(NodeKind.FUNCTION, name, node, **self._package_facts(node))
        self._visit_in_scope(node, fn)

    def _on_task(self, node: TSNode) -> None:
        body = self._child(node, "task_body_declaration")
        name = self._identifier(body) if body is not None else ""
        if not name:
            return
        task = self._new_node(NodeKind.TASK, name, node, **self._package_facts(node))
        self._visit_in_scope(node, task)

    def _package_facts(self, node: TSNode) -> dict[str, Any]:
        """The attrs of the package subroutine *node* that calls in other files
        need (:class:`PackageTask`): its arguments (#576) and `ifdef branches
        (#575), and the declaration's text when its body could be inlined (#284):
        only its formals touched, no timing control or call (#272's checks that
        do not depend on the call). One of a design unit (``of_unit``) may be called
        as ``b.put(x)`` (#721); nothing is kept if that only reads its arguments."""
        of_unit = self.scope.kind in _DATAFLOW_SCOPE_KINDS
        if self.scope.kind is not NodeKind.PACKAGE and not of_unit:
            return {}
        if of_unit:
            held = self._unit_scope(self._declared_unit(self._scope_of(node)), node) or {}
            same = [sub for subs in held.values() for sub in subs if sub.source == node]
            sub = same[0] if same else None
        else:
            sub = self._subroutine(node, local=False)
        if sub is None:
            return {}
        facts: dict[str, Any] = {
            "arguments": stored_formals(sub.formals),
            "branches": stored_branches(sub.branches) or None,
            "shared_use": self._use_in_file(sub).stored(),
            "of_unit": of_unit or None,
        }
        task = PackageTask.of(facts)
        if of_unit and not (task.moves or task.shared.calls):
            return {}
        inline = self._inline_body(sub)
        decl = inline.body.parent if inline is not None else None
        if inline is None or decl is None:
            return facts
        text = self._text(decl)
        if len(text) > INLINE_SOURCE_MAX:
            return facts
        if any(f.branches for f in sub.formals):
            # The text does not tell what is of which `ifdef branch (#510).
            text = f"{_FORMALS_PREFIX}{json.dumps(sub.formals)}\n{text}"
        facts["inline_source"] = text
        facts["skipped_code"] = [[list(w), list(r)] for w, r in inline.skipped] or None
        return facts

    def _on_constructor(self, node: TSNode) -> None:
        self._new_node(NodeKind.FUNCTION, "new", node, is_constructor=True)

    # -- subroutine calls in dataflow (#239) ---------------------------------------

    def _subroutine_decls(self, node: TSNode, out: list[TSNode]) -> None:
        """Function/task declarations under *node*, not inside a nested design
        unit, package or class (their own namespaces)."""
        for child in node.children:
            if child.type in ("function_declaration", "task_declaration"):
                out.append(child)
            elif child.type in _UNIT_DECL_TYPES or child.type in (
                "class_declaration",
                "package_declaration",
            ):
                continue
            else:
                self._subroutine_decls(child, out)

    def _unit_signal_names(self, unit: TSNode) -> tuple[frozenset[str], frozenset[str]]:
        """The ports and nets/variables *unit* declares, outside its subroutines,
        classes and nested units: what a subroutine body can mean by a free
        name that is a signal (a parameter or package constant is not). And
        those of them that a generate block declares (#476)."""
        out: set[str] = set()
        in_blocks: set[str] = set()

        def walk(node: TSNode, into: set[str]) -> None:
            for child in node.children:
                kind = child.type
                if kind in _UNIT_DECL_TYPES or kind in (
                    "function_declaration",
                    "task_declaration",
                    "class_declaration",
                ):
                    continue
                if kind == "ansi_port_declaration":
                    idents = self._children(child, *_IDENTIFIER_TYPES)
                    if idents:
                        into.add(self._text(idents[-1]))
                elif kind in ("port", "net_decl_assignment", "variable_decl_assignment"):
                    name = self._identifier(child)
                    if name:
                        into.add(name)
                elif kind in _PORT_NAME_LISTS:
                    into.update(self._text(i) for i in self._children(child, *_IDENTIFIER_TYPES))
                walk(child, in_blocks if kind == "generate_block" else into)

        walk(unit, out)
        return frozenset(out | in_blocks), frozenset(in_blocks)

    def _subroutine(
        self, decl: TSNode, local: bool, stored: list[Formal] | None = None
    ) -> _Subroutine | None:
        """The subroutine *decl* declares. *stored* is given for one of another
        file, whose rows this file's line map does not know: its arguments, if
        some are of an `` `ifdef `` branch, or an empty list (#510)."""
        body = self._child(decl, "function_body_declaration", "task_body_declaration")
        name = self._identifier(body) if body is not None else ""
        if body is None or not name:
            return None
        formals = stored or self._formals(decl, body, mapped=stored is None)
        return _Subroutine(
            name=name,
            formals=formals,
            decl=decl if local else None,
            source=decl,
            branches=self._branches(decl) if stored is None else (),
            home="" if local else self._home_of(decl),
        )

    def _home_of(self, decl: TSNode) -> str:
        """The package that the subroutine *decl* is of, ``@`` and the name of its
        design unit, or ``$unit``."""
        scope = self._scope_of(decl)
        if scope.type == "package_declaration":
            return self._identifier(scope)
        return f"@{self._declared_unit(scope)}" if scope.type in _CALLED_UNITS else "$unit"

    @staticmethod
    def _scope_of(decl: TSNode) -> TSNode:
        """The package or design unit around the subroutine *decl*, else the root."""
        node = decl
        while node.parent is not None:
            node = node.parent
            if node.type == "package_declaration" or node.type in _CALLED_UNITS:
                break
        return node

    def _declared_unit(self, node: TSNode) -> str:
        """The name of the design unit *node*."""
        return self._identifier(self._child(node, *_HEADER_TYPES) or node)

    def _formals(self, decl: TSNode, body: TSNode, mapped: bool) -> list[Formal]:
        """The arguments that *body*, of the subroutine *decl*, declares.

        One without a direction has that of the argument before it in the
        compile that reads it (LRM §13.3), so never one of a branch that compile
        skips (#510, as :meth:`_previous_port` for ports); the first is an
        input. Without *mapped*, no branch is known."""

        def branches_of(node: TSNode) -> tuple[BranchTest, ...]:
            return self._branches(node) if mapped else ()

        formals: list[Formal] = []
        # Per item: its branches, its direction, and whether that is its own.
        seen: list[tuple[tuple[BranchTest, ...], str, bool]] = []
        outer = branches_of(decl)
        items: list[TSNode] = []
        port_list = self._child(body, "tf_port_list")
        if port_list is not None:
            items.extend(self._children(port_list, "tf_port_item"))
        for item in self._children(body, "tf_item_declaration"):
            items.extend(self._children(item, "tf_port_declaration"))
        for item in items:
            here = branches_of(item)
            dir_node = self._child(item, "tf_port_direction")
            words = self._text(dir_node).split() if dir_node is not None else []
            direction = "input"
            if words:
                direction = words[-1]
            else:
                for branches, previous, own in reversed(seen):
                    if branches == here or (own and same_compile(here, branches)):
                        direction = previous
                        break
            seen.append((here, direction, bool(words)))
            idents: list[TSNode] = []
            if item.type == "tf_port_item":
                ident = self._child(item, *_IDENTIFIER_TYPES)
                if ident is not None:
                    idents = [ident]
            else:
                names = self._child(item, "list_of_tf_variable_identifiers")
                idents = self._children(names, *_IDENTIFIER_TYPES) if names else []
            for ident in idents:
                branches = branches_of(ident)
                conditional = not same_compile(outer, branches)
                if branches[: len(outer)] == outer:
                    branches = branches[len(outer) :]
                formals.append(Formal(self._text(ident), direction, conditional, branches))
        return formals

    def _unit_subroutines(self, unit: TSNode) -> dict[str, list[_Subroutine]]:
        decls: list[TSNode] = []
        self._subroutine_decls(unit, decls)
        out: dict[str, list[_Subroutine]] = {}
        for decl in decls:
            sub = self._subroutine(decl, local=True)
            if sub is not None:
                out.setdefault(sub.name, []).append(sub)
        return out

    def _visible(self, call: TSNode, subs: Sequence[_Subroutine]) -> list[_Subroutine]:
        """Those of the unit's declarations *subs* of one name that *call* can mean
        by it: in a generate block around the call, or in none, the innermost
        first (#476)."""
        here = self._block_path(call)
        at: dict[int, list[_Subroutine]] = defaultdict(list)
        for sub in subs:
            path = self._block_path(sub.decl) if sub.decl is not None else []
            if path == here[: len(path)]:
                at[len(path)].append(sub)
        return [sub for depth in sorted(at, reverse=True) for sub in at[depth]]

    def _said_in(self, sub: _Subroutine) -> dict[str, frozenset[tuple[int, ...]]]:
        """For each net of a generate block that the body of *sub* says, or that
        of a subroutine it calls: the blocks these subroutines are declared in.
        That is where the name is looked up, not where the call is (#476)."""
        if sub.said_in is None:
            found: dict[str, set[tuple[int, ...]]] = defaultdict(set)
            seen: set[int] = set()
            todo = [sub]
            while todo:
                decl = todo.pop().decl
                if decl is None or decl.id in seen:
                    continue
                seen.add(decl.id)
                idents: list[TSNode] = []
                self._find_all(decl, frozenset(_IDENTIFIER_TYPES), idents)
                where = tuple(self._block_path(decl))
                for name in self._block_nets.intersection(map(self._text, idents)):
                    found[name].add(where)
                calls = self._known_calls(decl, packages=False)
                todo.extend(callee.sub for _call, callee in calls)
            sub.said_in = {name: frozenset(where) for name, where in found.items()}
        return sub.said_in

    def _lookups(
        self, name: str, subs: Iterable[_Subroutine], site: TSNode
    ) -> list[tuple[int, ...] | None]:
        """Where a name that *subs*, called at *site*, read or drive is looked
        up: the generate blocks of each lookup, ``None`` for those of *site*."""
        if name not in self._block_nets:
            return [None]
        here = tuple(self._block_path(site))
        found = {where for sub in subs for where in self._said_in(sub).get(name, ())}
        return [None if where == here else where for where in sorted(found)] or [None]

    def _file_subroutines(self, node: TSNode) -> dict[str, list[_Subroutine]]:
        """Subroutines declared in this file's packages and at file scope (#239):
        their argument directions are known, but their bodies cannot see a
        unit's signals."""
        if self._file_subs is None:
            root = self._root(node)
            decls: list[TSNode] = []
            self._subroutine_decls(root, decls)
            for pkg in self._children(root, "package_declaration"):
                self._subroutine_decls(pkg, decls)
            self._file_subs = {}
            for decl in decls:
                sub = self._subroutine(decl, local=False)
                if sub is not None:
                    self._file_subs.setdefault(sub.name, []).append(sub)
        return self._file_subs

    def _declared(
        self, unit: Sequence[_Subroutine], file: Sequence[_Subroutine], compile_: Branches
    ) -> list[_Subroutine]:
        """Those of the declarations of a name in this *unit* and this *file*
        that the compile *compile_* may mean: that of the unit, else those of the
        file. Of two in the unit that no `` `ifdef `` tells apart it is the first."""
        for sub in unit:
            if same_compile(compile_, sub.branches):
                return [sub]
        return [sub for sub in file if same_compile(compile_, sub.branches)]

    def _callees(
        self,
        here: Branches,
        tests: Iterable[Branches],
        meant: Callable[[Branches], list[_Subroutine]],
    ) -> list[_Callee]:
        """The subroutines that a call in the branches *here* means, each once
        (#575): first that of the compile that reads *here* and defines no more,
        then those of the other compiles. *meant* tells which ones a compile may
        mean, and *tests* are the branches that make a difference. Several in one
        compile each count as those of another compile do (#576). If there is only
        one declaration, it is that of the call: the code needs the define."""
        out: list[_Callee] = []
        first = True
        for at, way in enumerate(_ways(here, tests)):
            subs = meant((*here, *way))
            first = first and (at > 0 or not subs)
            for sub in subs:
                if not any(sub is c.sub for c in out):
                    out.append(_Callee(sub, at > 0 or len(subs) > 1, way, len(subs) == 1))
        if first and len(out) == 1:
            return [out[0]._replace(skipped=False)]
        return out

    def _known_calls(self, region: TSNode, packages: bool = True) -> list[tuple[TSNode, _Callee]]:
        """``(call, subroutine)`` for each call under *region* to a subroutine
        this unit can see: by its bare name, or of a package as ``pkg::f``
        (``obj.f`` calls are not followed). A call that several `` `ifdef ``
        branches declare is there once for each (:meth:`_callees`). Without
        *packages*, only what the file declares is looked up: enough where an
        output argument is illegal (LRM 13.4), as in an ``assign``."""
        calls: list[TSNode] = []
        types = {"tf_call", "method_call_body"} if packages else {"tf_call"}
        self._find_all(region, frozenset(types), calls)
        out: list[tuple[TSNode, _Callee]] = []
        for call in calls:
            if packages:
                if call.id not in self._resolved:
                    self._resolved[call.id] = self._resolve_call(call)
                callees, wanted = self._resolved[call.id]
                self._wanted |= wanted
            else:
                unit, file = self._near(call)
                tests = [sub.branches for sub in (*unit, *file)]
                here = self._branches(call) if any(tests) else ()
                callees = self._callees(here, tests, partial(self._declared, unit, file))
            out += [(call, callee) for callee in callees]
        return out

    def _near(self, call: TSNode) -> tuple[Sequence[_Subroutine], Sequence[_Subroutine]]:
        """The declarations of the bare name *call* calls: in the unit
        (:meth:`_visible`), in the file. One in a block that is not around the call
        counts when nothing else has the name: a syntax error may hide the block."""
        callee = self._child(call, "hierarchical_identifier")
        if call.type != "tf_call" or callee is None or callee.named_child_count != 1:
            return (), ()
        name = self._hier_root(callee)
        subs = self._unit_subs.get(name, ())
        unit, file = self._visible(call, subs), self._file_subroutines(call).get(name, ())
        if subs and not unit and not file and not any(self._package_targets(call)[1:]):
            return subs, file
        return unit, file

    # -- package calls (#284, #576) ------------------------------------------------

    def _root(self, node: TSNode) -> TSNode:
        while node.parent is not None:
            node = node.parent
        return node

    def _unit_imports(self, unit: TSNode) -> tuple[dict[str, set[_Import]], set[_Import]]:
        """The packages *unit* imports, at file scope or in its own body (not
        in a nested unit, class or subroutine): ``(name -> packages of an
        explicit import, wildcard packages)``."""
        decls: list[TSNode] = list(self._children(self._root(unit), "package_import_declaration"))

        def walk(node: TSNode) -> None:
            for child in node.children:
                if child.type == "package_import_declaration":
                    decls.append(child)
                elif child.type not in _UNIT_DECL_TYPES and child.type not in (
                    "class_declaration",
                    "function_declaration",
                    "task_declaration",
                ):
                    walk(child)

        walk(unit)
        return self._import_items(decls)

    def _import_items(
        self, decls: Iterable[TSNode]
    ) -> tuple[dict[str, set[_Import]], set[_Import]]:
        """What the import declarations *decls* bring, as for :meth:`_unit_imports`."""
        explicit: dict[str, set[_Import]] = {}
        wildcard: set[_Import] = set()
        for decl in decls:
            for item in self._children(decl, "package_import_item"):
                idents = self._children(item, *_IDENTIFIER_TYPES)
                if not idents:
                    continue
                package = self._text(idents[0]), self._branches(item)
                if len(idents) > 1:
                    explicit.setdefault(self._text(idents[1]), set()).add(package)
                else:
                    wildcard.add(package)
        return explicit, wildcard

    def _imports_inside(self, decl: TSNode) -> tuple[dict[str, set[_Import]], set[_Import]]:
        """The packages that the subroutine *decl* imports in its own body (#704)."""
        if decl.id not in self._inner_imports:
            decls: list[TSNode] = []
            self._find_all(decl, frozenset({"package_import_declaration"}), decls)
            self._inner_imports[decl.id] = self._import_items(decls)
        return self._inner_imports[decl.id]

    def _package_subs(self, node: TSNode) -> dict[str, list[_Subroutine]]:
        """This file's package subroutines by ``pkg.name``."""
        if self._pkg_subs is None:
            self._pkg_subs = {}
            for pkg in self._children(self._root(node), "package_declaration"):
                name = self._identifier(pkg)
                decls: list[TSNode] = []
                self._subroutine_decls(pkg, decls)
                for decl in decls:
                    sub = self._subroutine(decl, local=False)
                    if name and sub is not None:
                        self._pkg_subs.setdefault(f"{name}.{sub.name}", []).append(sub)
        return self._pkg_subs

    def _extern_sub(self, key: str) -> list[tuple[_Subroutine, Branches]]:
        """Another file's package subroutine *key* (``pkg.name``), from each
        declaration pass 1 recorded for it, and the branches of each; one for
        those that are the same but for the branches."""
        if key not in self._extern_subs:
            given = self._extern_tasks.get(key, ())
            tasks = [PackageTask(given)] if isinstance(given, str) else given
            parsed: dict[PackageTask, _Subroutine | None] = {}
            for task in tasks:
                same = task._replace(branches=())
                if same not in parsed:
                    parsed[same] = self._parsed_task(key, same)
                sub = parsed[same]
                if sub is not None:
                    self._extern_subs.setdefault(key, []).append((sub, task.branches))
        return self._extern_subs.setdefault(key, [])

    def _parsed_task(self, key: str, task: PackageTask) -> _Subroutine | None:
        pkg, _dot, name = key.partition(".")
        text = task.text
        if not text:
            return _Subroutine(
                name=name, formals=list(task.formals), decl=None, home=pkg, shared=task.shared
            )
        stored: list[Formal] = []
        if text.startswith(_FORMALS_PREFIX):
            first, _nl, text = text.partition("\n")
            stored = read_formals(json.loads(first.removeprefix(_FORMALS_PREFIX)))
        decl = self._parsed_declaration(f"package {pkg.lstrip('@')};\n{text}\nendpackage\n")
        if decl is None or decl.type != "task_declaration":
            return None
        sub = self._subroutine(decl, local=False, stored=stored)
        if sub is None or sub.name != name:
            return None
        sub.skipped, sub.shared, sub.home = task.skipped, task.shared, pkg
        return sub

    def _parsed_declaration(self, text: str) -> TSNode | None:
        """The only task or function of the package that *text* declares, None
        for text that does not parse."""
        _source, tree = _parsed(_extern_parser(), text.encode())
        self._extern_trees.append(tree)
        decls: list[TSNode] = []
        for pkg in self._children(tree.root_node, "package_declaration"):
            self._subroutine_decls(pkg, decls)
        self._extern_ids.update(decl.id for decl in decls)
        return decls[0] if len(decls) == 1 and not decls[0].has_error else None

    def _package_targets(self, call: TSNode) -> tuple[str, list[_Import], list[_Import]]:
        """What a call may name in a package: ``(name, packages,
        wildcard packages)``. ``pkg::t(...)`` names one package; a bare name the
        ones that import it, an explicit ``import p::t`` before a wildcard one."""
        if call.type == "method_call_body":
            method = call.parent
            if method is None or not any(c.type == "::" for c in method.children):
                return "", [], []
            prefix = self._child(method, "primary")
            name_node = self._child(call, *_IDENTIFIER_TYPES)
            pkg = self._bare_name(prefix) if prefix is not None else ""
            if not pkg or name_node is None:
                return "", [], []
            return self._text(name_node), [(pkg, ())], []
        callee = self._child(call, "hierarchical_identifier")
        if callee is None or callee.named_child_count != 1:
            return "", [], []
        name = self._hier_root(callee)
        explicit, wildcard = self._imports
        around = call.parent
        while around is not None and around.type not in _SUBROUTINE_TYPES:
            around = around.parent
        if around is not None:
            inner = self._imports_inside(around)
            explicit = {**explicit, **inner[0]}
            wildcard = wildcard | inner[1]
        return name, sorted(explicit.get(name, ())), sorted(wildcard)

    @staticmethod
    def _imported(
        nearest: Callable[[Branches], list[_Subroutine]],
        levels: Iterable[list[tuple[Branches, bool, list[tuple[_Subroutine, Branches]]]]],
        compile_: Branches,
    ) -> list[_Subroutine]:
        """The subroutines a call may mean in the compile *compile_*: the *nearest*
        one, else those of the packages of the first of the *levels* that this
        compile imports. Per package: the branches of its import, whether it is of
        this file (whose first declaration counts), and its declarations with
        their branches."""
        near = nearest(compile_)
        if len(near) == 1:
            return near
        for level in levels:
            packages = [each for each in level if same_compile(compile_, each[0])]
            if not packages:
                continue
            subs: dict[int, _Subroutine] = {}
            for _branches, own, declared in packages:
                there = [each for each, tests in declared if same_compile(compile_, tests)]
                subs.update((id(each), each) for each in (there[:1] if own else there))
            return list(subs.values()) or near
        return near

    def _resolve_call(self, call: TSNode) -> tuple[list[_Callee], frozenset[str]]:
        """What *call* means, and the names (``pkg.name``) looked up in packages of
        other files for it. A name that this file declares, too, is the package's
        in the compiles that skip that declaration (#575)."""
        if (through := self._call_owner(call)) is not None:
            return self._resolve_through(call, *through)
        unit, file = self._near(call)
        tests = [sub.branches for sub in (*unit, *file)]
        nearest = partial(self._declared, unit, file)
        here = self._branches(call)
        name, *imported = self._package_targets(call)
        if (
            not name
            or not any(imported)
            or all(len(nearest((*here, *way))) == 1 for way in _ways(here, tests))
        ):
            return self._callees(here, tests, nearest), frozenset()
        own = self._package_subs(call)
        local = {key.partition(".")[0] for key in own}
        wanted: set[str] = set()
        found: dict[str, list[tuple[_Subroutine, Branches]]] = {}
        for pkg, branches in [each for level in imported for each in level]:
            key = f"{pkg}.{name}"
            tests.append(branches)
            if pkg in local:
                found[pkg] = [(sub, sub.branches) for sub in own.get(key, ())]
            else:
                wanted.add(key)
                found[pkg] = self._extern_sub(key)
            tests += [declared for _sub, declared in found[pkg]]
        levels = [
            [(branches, pkg in local, found[pkg]) for pkg, branches in level] for level in imported
        ]
        meant = partial(self._imported, nearest, levels)
        return self._callees(here, tests, meant), frozenset(wanted)

    # -- calls through an instance or an interface port (#721) ----------------------

    def _call_owner(self, call: TSNode) -> tuple[str, str, frozenset[str]] | None:
        """``(subroutine, path, units)`` of the call ``path.subroutine(...)``: the
        design units of which *path*, an instance or an interface port that the call
        sees, may be. None for another call, as one of a method of an object."""
        if call.type == "tf_call":
            whole = self._child(call, "hierarchical_identifier")
            if whole is None or whole.named_child_count < 2:
                return None
            text = self._text(whole)
        else:
            whole = call.parent
            name_node = self._child(call, *_IDENTIFIER_TYPES)
            before = None if whole is None else self._child(whole, "primary")
            if whole is None or before is None or name_node is None:
                return None
            if self._child(whole, ".") is None:
                return None
            text = f"{self._text(before)}.{self._text(name_node)}"
        return self._path_owner(call, text, "()")

    def _path_owner(
        self, call: TSNode, text: str, mark: str = ""
    ) -> tuple[str, str, frozenset[str]] | None:
        """:meth:`_call_owner` for the name *text* at the node *call*. *mark* is what
        the warning of a name that is not followed has behind it."""
        steps = hier_steps(without_comments(text).strip().removeprefix("$root."))
        if len(steps) > 1 and steps[0].name == self._unit_name and not steps[0].selects:
            seen = self._seen(call, steps[0].name)
            steps = steps[1:] if seen is None else steps
        if not steps:
            return None
        self._note_indices(call, steps)
        *path, last = steps
        if not path:
            return last.name, "", frozenset({self._unit_name})
        seen = self._seen(call, path[0].name)
        if seen is not None and not seen[1]:
            return None  # an object of a class, a member
        found: dict[int, set[str]] = defaultdict(set)
        for name, labels, blocks, unit in self._instances_of(call):
            depth = len(labels) - (len(path) - 1)
            if (
                name == path[-1].name
                and depth >= 0
                and labels[depth:] == [step.name for step in path[:-1]]
                and all(lo <= call.start_byte < hi for lo, hi in blocks[:depth])
            ):
                found[depth].add(unit)
        units = found[max(found)] if found else set()
        other = {unit for unit in units if self._unit_scope(unit, call) is None}
        if not units or other:  # the link knows whether there is such a unit
            known = [] if "interface" in units else sorted(other)
            self._outer_calls.setdefault(self._unit_name, {})[hier_name(steps) + mark] = known
        return last.name, hier_name([*path, last])[: -len(last.name) - 1], frozenset(units)

    def _instances_of(self, node: TSNode) -> list[_Instance]:
        """The instances and interface ports that the design unit of *node* declares."""
        holder = self._holder(node)
        if holder.id not in self._held_instances:
            out: list[_Instance] = []

            def walk(at: TSNode, labels: list[str], blocks: list[tuple[int, int]]) -> None:
                for child in at.children:
                    if child.type in _HOLDER_TYPES:
                        continue
                    if child.type == "generate_block" and not _chain_block(child):
                        extent = child.start_byte, child.end_byte
                        walk(child, [*labels, self._identifier(child)], [*blocks, extent])
                        continue
                    if child.type in _INSTANCE_TYPES and child.parent is not None:
                        name = self._child(child, "name_of_instance")
                        unit = self._identifier(child.parent)
                        if name is not None and unit:
                            out.append((self._identifier(name), labels, blocks, unit))
                    elif child.type in (
                        "ansi_port_declaration",
                        "net_decl_assignment",
                    ) and self._may_be_bus(child):
                        names = self._children(child, *_IDENTIFIER_TYPES)
                        out.append((self._text(names[-1]), [], [], self._bus_type(child)))
                    walk(child, labels, blocks)

            walk(holder, [], [])
            self._held_instances[holder.id] = holder, out
        return self._held_instances[holder.id][1]

    def _bus_type(self, port: TSNode) -> str:
        """The interface that the declaration *port* (:meth:`_may_be_bus`) names, without
        its modport."""
        if port.type == "net_decl_assignment":
            around = port.parent.parent if port.parent is not None else None
            return self._identifier(around) if around is not None else ""
        at: TSNode | None = port
        while at is not None:
            header = self._child(
                at, "interface_port_header", "variable_port_header", "net_port_header"
            )
            if header is not None:
                found = _WORD_RE.search(without_comments(self._text(header)))
                return found[0] if found else ""
            at = at.prev_named_sibling
        return ""

    def _unit_scope(self, name: str, node: TSNode) -> dict[str, list[_Subroutine]] | None:
        """The subroutines of the design unit *name* as calls from outside see them, if
        the file of *node* declares it."""
        if self._units_here is None:
            self._units_here = {}
            found: list[TSNode] = []
            self._find_all(self._root(node), _CALLED_UNITS, found)
            for unit in found:
                decls: list[TSNode] = []
                self._subroutine_decls(unit, decls)
                subs = self._units_here.setdefault(self._declared_unit(unit), {})
                for decl in decls:
                    sub = self._subroutine(decl, local=False)
                    if sub is not None:
                        subs.setdefault(sub.name, []).append(sub)
        return self._units_here.get(name)

    def _through(self, sub: _Subroutine, path: str) -> _Subroutine:
        """*sub* as a call through *path* means it."""
        if not path:
            return sub
        key = id(sub), path
        if key not in self._bound:
            self._own_use(sub)
            self._bound[key] = replace(sub, path=path, effects=None, wanted=frozenset())
        return self._bound[key]

    def _resolve_through(
        self, call: TSNode, name: str, path: str, units: frozenset[str]
    ) -> tuple[list[_Callee], frozenset[str]]:
        """:meth:`_resolve_call` for the subroutine *name* of the *units* behind *path*."""
        here = self._branches(call)
        wanted: set[str] = set()
        held: list[tuple[bool, list[tuple[_Subroutine, Branches]]]] = []
        for unit in sorted(units):
            scope = self._unit_scope(unit, call)
            if not path:  # ``top.f()`` in ``top``
                subs = self._visible(call, self._unit_subs.get(name, ()))
                held.append((True, [(sub, sub.branches) for sub in subs]))
            elif scope is not None:
                subs = scope.get(name, [])
                held.append((True, [(self._through(sub, path), sub.branches) for sub in subs]))
            else:
                key = f"@{unit}.{name}"
                wanted.add(key)
                found = self._extern_sub(key)
                held.append((False, [(self._through(sub, path), tests) for sub, tests in found]))

        def meant(compile_: Branches) -> list[_Subroutine]:
            out: list[_Subroutine] = []
            for own, declared in held:
                there = [sub for sub, tests in declared if same_compile(compile_, tests)]
                out += there[:1] if own else there
            return out

        tests = [branches for _own, declared in held for _sub, branches in declared]
        return self._callees(here, tests, meant), frozenset(wanted)

    def _call_arguments(self, call: TSNode, callee: _Callee) -> list[_Argument]:
        """The arguments of *call*, and the one of *callee* each binds to, in the
        compile that means it.

        Both-branches mode reads arguments of skipped `` `ifdef `` branches, in
        the call and in the declaration. By position they bind as the
        connections of an instance do (:func:`match_positional`, #487, #510). One
        of a skipped branch that finds no place so binds as in the compile that
        reads its branch: it stands for one that compile does not skip."""
        args = self._child(call, "list_of_arguments")
        if args is None:
            return []
        sub = callee.sub
        outer = (*self._branches(call), *callee.compile)

        def conditional(node: TSNode) -> bool:
            return not same_compile(outer, self._branches(node))

        by_name: list[_Argument] = []
        ordered: list[TSNode] = []
        name: str | None = None  # in `.name(expression)`: the name, once read
        named = False
        for child in args.children:
            if child.type == ".":
                named, name = True, None
                if ordered and ordered[-1].type == ",":
                    ordered.pop()  # it ends no place
            elif not named:
                ordered.append(child)
            elif child.type == ")":
                named = False
            elif name is None and child.type in _IDENTIFIER_TYPES:
                name = self._text(child)
            elif child.type == "expression":
                formal = sub.formal(name or "", (*callee.compile, *self._branches(child)))
                by_name.append(_Argument(child, False, conditional(child), formal))
        slots = self._ordered_slots(ordered, ("expression",), conditional)
        bound = match_positional(
            [(skipped, text) for _node, text, skipped in slots],
            [formal.conditional for formal in sub.ports],
        )
        out: list[_Argument] = []
        for (node, text, skipped), index in zip(slots, bound, strict=True):
            place = sub.ports[index] if index is not None else None
            if place is None and skipped:
                here = (*callee.compile, *self._branches(node))
                given = [n for n, _t, _s in slots if same_compile(here, self._branches(n))]
                there = [f for f in sub.formals if same_compile(here, f.branches)]
                if len(given) <= len(there):
                    place = there[given.index(node)]
            out.append(_Argument(node, not text, skipped, place))
        return [arg for arg in out + by_name if self._goes_with(arg.node, sub)]

    def _goes_with(self, argument: TSNode, sub: _Subroutine) -> bool:
        """Whether a compile may read both the *argument* of a call and the
        declaration *sub* (#575): not if one `ifdef has them in two branches."""
        if not sub.branches:
            return True
        needed = {test.condition: test.holds for test in sub.branches if test.condition}
        return all(needed.get(t.condition, t.holds) == t.holds for t in self._branches(argument))

    def _call_bindings(self, call: TSNode, callee: _Callee) -> list[tuple[TSNode, str]]:
        """``(actual expression, direction)`` for each argument of *call*."""
        return [
            (arg.node, arg.formal.direction if arg.formal is not None else "input")
            for arg in self._call_arguments(call, callee)
            if not arg.blank
        ]

    def _expr_lvalue_roots(self, expr: TSNode, out: list[TSNode]) -> None:
        """Root identifiers an output actual drives: a (selected) name, or the
        names of a concatenation, a streaming one too; anything else drives
        nothing."""
        node = self._strip_parens(expr)
        if node.type == "expression" and node.named_child_count == 1:
            node = node.named_children[0]
        if node.type == "primary":
            hier = self._child(node, "hierarchical_identifier")
            if hier is not None:
                out.append(hier)
                return
            concat = self._child(node, "concatenation")
            if concat is not None:
                for inner in self._children(concat, "expression"):
                    self._expr_lvalue_roots(inner, out)
                return
            stream = self._child(node, "streaming_concatenation")
            if stream is not None:
                self._stream_roots(stream, out)
                return
            item = self._child(node, "function_subroutine_call")
            if item is not None and self._package_item(self._sole_call(item)):
                out.append(self._sole_call(item))

    def _call_flow(self, call: TSNode, callee: _Callee) -> _CallFlow:
        """What *call* moves if it means *callee*."""
        return self._call_moves(call, callee)._replace(effects=self._sub_effects(callee.sub))

    def _call_moves(self, call: TSNode, callee: _Callee) -> _CallFlow:
        """:meth:`_call_flow` by the arguments alone."""
        driven: list[TSNode] = []
        data: set[str] = set()
        index: set[str] = set()
        for actual, direction in self._call_bindings(call, callee):
            roots: list[TSNode] = []
            if direction in _OUT_DIRECTIONS:
                self._expr_lvalue_roots(actual, roots)
                driven.extend(roots)
            idents: list[TSNode] = []
            self._collect_signal_idents(actual, idents)
            root_ids = {n.id for n in roots}
            for ident in idents:
                name = self._hier_root(ident)
                if direction in _IN_DIRECTIONS:
                    data.add(name)
                elif ident.id not in root_ids:
                    index.add(name)
        data.discard("")
        index.discard("")
        return _CallFlow(driven, data, index, _Effects())

    def _sites(self, region: TSNode, calls: Sequence[tuple[TSNode, _Callee, _CallFlow]]) -> _Sites:
        """What the assignments of *region* and its *calls* drive and read. Event
        and delay controls are clock-domain evidence, not reads."""
        drives, written = self._only_written(self._assignments(region))
        read_back: set[int] = set()
        skipped_drives: list[TSNode] = []
        others: list[tuple[TSNode, _Subroutine, set[int]]] = []
        for call, callee, flow in calls:
            # An inout actual is read as well as driven.
            both = {
                n.id
                for actual, direction in self._call_bindings(call, callee)
                if direction in ("inout", "ref")
                for n in self._lvalue_nodes(actual)
            }
            if callee.skipped:
                skipped_drives.extend(flow.driven)
                others.append((call, callee.sub, {n.id for n in flow.driven} - both))
            else:
                drives.extend(flow.driven)
                written |= {n.id for n in flow.driven}
                read_back |= both
        written -= read_back
        idents: list[TSNode] = []
        self._collect_signal_idents(region, idents, skip=frozenset({"event_control"}))
        for call, callee, _flow in calls:
            if not callee.skipped and callee.sub.branches:
                # An argument that only the other declarations are called with.
                written |= {
                    n.id
                    for n in idents
                    if self._inside(n, [call]) and not self._goes_with(n, callee.sub)
                }
        return _Sites(
            drives=drives,
            reads=[n for n in idents if n.id not in written],
            skipped_drives=skipped_drives,
            skipped_reads=[
                n
                for call, sub, only_driven in others
                for n in idents
                if n.id in written
                and n.id not in only_driven
                and self._inside(n, [call])
                and self._goes_with(n, sub)
            ],
        )

    def _sub_effects(self, sub: _Subroutine) -> _Effects:
        """The unit signals *sub*'s body reads and writes, through the calls it
        makes too (#239): free names the unit declares as a port, net or
        variable, ``p.q`` (#571), those that may be a variable it imports or one of
        ``$unit`` (#704), which the link tells from constants, and ``pk::v`` (#573).
        Its arguments, locals and own name are excluded, as are parameters; a recursive
        call contributes nothing more. For one of a package, see
        :meth:`_shared_effects`."""
        if sub.effects is not None:
            self._wanted |= sub.wanted
            return sub.effects
        if sub.decl is None and sub.home:
            return self._shared_effects(sub)
        if sub.decl is None or sub.busy:
            return _Effects()
        sub.busy = True
        outer, self._wanted = self._wanted, set()
        try:
            body = self._child(sub.decl, "function_body_declaration", "task_body_declaration")
            assert body is not None
            own = self._own_names(sub, body)
            calls = [(call, c, self._call_flow(call, c)) for call, c in self._known_calls(body)]
            sites = self._sites(body, calls)
            reads = {self._hier_root(n) for n in sites.reads}
            writes = {self._root_name(n) for n in sites.drives}
            for _call, callee, flow in calls:
                if not callee.skipped:
                    reads |= flow.effects.sure_reads
                    writes |= flow.effects.sure_writes
            all_reads = reads.union(
                map(self._hier_root, sites.skipped_reads), *(c[2].effects.reads for c in calls)
            )
            all_writes = writes.union(
                map(self._root_name, sites.skipped_drives), *(c[2].effects.writes for c in calls)
            )
            # What only its own loops give it is nothing it reads (#750).
            loops = self._loop_variables(body, calls, own)
            all_loops = loops.union(*(c[2].effects.loops for c in calls))
            all_reads -= loops
            reads -= loops
            effects = _Effects(
                *(
                    frozenset(self._seen_in(sub, names, own))
                    for names in (all_reads, all_writes, reads, writes, all_loops - all_reads)
                )
            )
            sub.wanted = frozenset(self._wanted)
        finally:
            sub.busy = False
            self._wanted |= outer
        sub.effects = effects
        return effects

    # -- variables of packages in subroutines (#704) -------------------------------

    def _own_names(self, sub: _Subroutine, body: TSNode) -> set[str]:
        """What a bare name in the *body* of *sub* means in it: its arguments,
        locals, loop variables and its own name."""
        loops: list[TSNode] = []
        self._find_all(body, frozenset({"loop_variables", "loop_variables1"}), loops)
        return {
            sub.name,
            *(f.name for f in sub.formals),
            *self._local_decl_names(body),
            *(word for node in loops for word in _WORD_RE.findall(self._text(node))),
        }

    def _file_variables(self, node: TSNode) -> frozenset[str]:
        """The variables that the file of *node* declares in ``$unit``."""
        out: set[str] = set()
        for child in self._root(node).children:
            if child.type not in _UNIT_DECL_TYPES and child.type not in (
                "package_declaration",
                "function_declaration",
                "task_declaration",
                "class_declaration",
            ):
                out |= self._unit_signal_names(child)[0]
                if child.type in ("variable_decl_assignment", "net_decl_assignment"):
                    out.add(self._identifier(child))
        return frozenset(out)

    def _seen_in(self, sub: _Subroutine, names: Iterable[str], own: Container[str]) -> set[str]:
        """What *names*, in the body of *sub* of the design unit, mean outside of it:
        signals of the unit, and what may be a variable of a package or ``$unit``, as
        the unit calls it. *own* are those of the body itself."""
        out: set[str] = set()
        for name in names:
            if "::" in name or is_hier_name(name):
                out.add(name)
            elif name and name not in own:
                found, decided = self._imported_inside(sub, name)
                out |= found
                if not decided and (name in self._unit_names or self._may_be_shared(name)):
                    out.add(name)
        return out

    def _imported_inside(self, sub: _Subroutine, name: str) -> tuple[set[str], bool]:
        """The variables (``pk::v``) that *name* may be by an import in the body of
        *sub*, which comes before all that is around it, and whether it is one of
        them for sure: the package may be in another file."""
        if sub.source is None:
            return set(), False
        explicit, wildcard = self._imports_inside(sub.source)
        packages = {package for package, _branches in explicit.get(name, wildcard)}
        found = {package for package in packages if self._may_declare(package, name)}
        known = any(name in (self._packages or {}).get(p, (frozenset(),))[0] for p in found)
        return {f"{package}::{name}" for package in found}, name in explicit or known

    def _may_be_shared(self, name: str) -> bool:
        """Whether *name*, which the design unit declares as no signal, may be a
        variable of a package it imports or of ``$unit``."""
        if not name or name in self._unit_names or name in self._unit_constants:
            return False
        explicit, wildcard = self._imports
        packages = {package for package, _branches in explicit.get(name, wildcard)}
        return name in self._file_nets or any(self._may_declare(p, name) for p in packages)

    def _may_declare(self, package: str, name: str) -> bool:
        """Whether *package* may have a variable *name*: False only if this file
        declares the package without one, and it exports nothing."""
        found = (self._packages or {}).get(package)
        if found is None:
            return True
        variables, exports = found
        return exports or name in variables

    def _packages_here(self, node: TSNode) -> dict[str, tuple[frozenset[str], bool]]:
        """The packages that the file of *node* declares: the variables of each, and
        whether it exports."""
        out: dict[str, tuple[frozenset[str], bool]] = {}
        for package in self._children(self._root(node), "package_declaration"):
            exported = self._find_first(package, "package_export_declaration", max_depth=4)
            variables, exports = out.get(self._identifier(package), (frozenset(), False))
            out[self._identifier(package)] = (
                variables | self._unit_signal_names(package)[0],
                exports or exported is not None,
            )
        return out

    def _shared_effects(self, sub: _Subroutine) -> _Effects:
        """What *sub*, of a package or ``$unit``, reads and writes of the variables of
        packages, itself and in what it calls, as ``pk::v`` or ``$unit::v``; one of
        ``$unit`` may say a hierarchical name, too (#571)."""
        wanted: set[str] = set()
        use = [set[str](), set[str](), set[str](), set[str]()]
        seen: dict[tuple[int, str], bool] = {}
        todo = [(sub, True, sub.path)]
        while todo:
            each, sure, at = todo.pop()
            here = id(each), at
            if seen.get(here, False) or (here in seen and not sure) or at.count(".") > MAX_THROUGH:
                continue
            seen[here] = sure
            held = self._own_use(each)
            for into, names in zip(use if sure else use[:2], held[:4], strict=False):
                into.update(
                    name if name[0] != "." else at + (any_element(name) if at else name)
                    for name in names
                )
            todo += [
                (callee, sure and always, _behind(at, callee.path))
                for callee, always in each.local_calls
            ]
            for call, always in held.calls:
                path, _bar, key = call.rpartition(CALL_PATH_SEP)
                wanted.add(key)
                todo += [
                    (
                        callee,
                        sure and always and same_compile((), branches),
                        _behind(at, path),
                    )
                    for callee, branches in self._extern_sub(key)
                ]
        self._wanted |= wanted
        sub.wanted = frozenset(wanted)
        sub.effects = _Effects(*map(frozenset, use))
        return sub.effects

    def _use_in_file(self, sub: _Subroutine) -> SharedUse:
        """What the calls of the package subroutine *sub* in other files need to know:
        :meth:`_own_use` with that of the subroutines of this file that it calls.
        ``$unit`` is another one there."""
        use = [set[str](), set[str](), set[str](), set[str]()]
        calls: dict[str, bool] = {}
        seen: dict[tuple[int, str], bool] = {}
        todo = [(sub, True, "")]
        while todo:
            each, sure, at = todo.pop()
            here = id(each), at
            if seen.get(here, False) or (here in seen and not sure) or at.count(".") > MAX_THROUGH:
                continue
            seen[here] = sure
            held = self._own_use(each)
            for into, names in zip(use if sure else use[:2], held[:4], strict=False):
                into.update(at + any_element(n) for n in names if n[0] == ".")
                into.update(n for n in names if not (n.startswith("$unit::") or is_hier_name(n)))
            for call, always in held.calls:
                path, _bar, key = call.rpartition(CALL_PATH_SEP)
                if path := _behind(at, any_element(path)):
                    key = f"{path.removeprefix('.')}{CALL_PATH_SEP}{key}"
                calls[key] = calls.get(key, False) or (sure and always)
            todo += [
                (callee, sure and always, _behind(at, callee.path))
                for callee, always in each.local_calls
            ]
        reads, writes, sure_reads, sure_writes = (tuple(sorted(names)) for names in use)
        return SharedUse(reads, writes, sure_reads, sure_writes, tuple(sorted(calls.items())))

    def _own_use(self, sub: _Subroutine) -> SharedUse:
        """What the body of *sub* itself uses, and calls in other files; what it calls in
        this one is in ``local_calls``. It does not depend on what other files hold."""
        if sub.shared is not None or sub.source is None:
            return sub.shared or SharedUse()
        if self._packages is None:
            self._packages = self._packages_here(sub.source)
        sub.shared = SharedUse()
        body = self._child(sub.source, "function_body_declaration", "task_body_declaration")
        if body is None:
            return sub.shared
        scope = self._scope_of(sub.source)
        in_package = scope.type == "package_declaration"
        in_unit = sub.home[:1] == "@"
        in_file = self._file_variables(scope)
        declared = self._unit_signal_names(scope)[0] if in_package or in_unit else in_file
        variables = declared
        saved = self._unit_subs, self._imports, self._wanted, self._unit_name, self._unit_names
        self._imports = explicit, wildcard = self._unit_imports(scope)
        self._unit_subs = self._package_scope(scope) if in_package else {}
        if in_unit:
            self._unit_name, self._unit_names = sub.home[1:], declared
            self._unit_subs = self._unit_scope(sub.home[1:], scope) or {}
        others: dict[str, bool] = {}
        resolved = self._resolved
        if in_unit:  # a name in it means another _Subroutine there than for its own unit
            self._resolved = self._resolved_outside
        try:
            calls: list[tuple[TSNode, _Callee, _CallFlow]] = []
            for call, callee in self._known_calls(body):
                if callee.sub.source is not None and callee.sub.source.id not in self._extern_ids:
                    sub.local_calls.append((callee.sub, not callee.skipped))
                    calls.append((call, callee, self._call_moves(call, callee)))
            found: list[TSNode] = []
            self._find_all(body, frozenset({"tf_call", "method_call_body"}), found)
            for call in found:
                always = same_compile(sub.branches, self._branches(call))
                through = self._call_owner(call)
                for key in self._resolved[call.id][1] if call.id in self._resolved else ():
                    if through is not None:
                        key = f"{through[1]}{CALL_PATH_SEP}{key}"
                    others[key] = others.get(key, False) or always
            sites = self._sites(body, calls)
        finally:
            self._unit_subs, self._imports, self._wanted, self._unit_name, self._unit_names = saved
            self._resolved = resolved
        own = self._own_names(sub, body)
        constants = self._constants_of(scope) if wildcard else frozenset()
        may_have = self._may_declare

        def meant(names: Iterable[str]) -> set[str]:
            out: set[str] = set()
            for name in names:
                if "::" in name or (is_hier_name(name) and not in_package):
                    out.add(f".{name}" if in_unit and "::" not in name else name)
                    continue
                if not name or name in own or is_hier_name(name):  # none in a package
                    continue
                found, decided = self._imported_inside(sub, name)
                out |= found
                if decided:
                    continue
                if name in variables:
                    out.add(f".{name}" if in_unit else f"{sub.home}::{name}")
                elif name in explicit:
                    out.update(f"{p}::{name}" for p, _ in explicit[name] if may_have(p, name))
                elif wildcard:
                    if name not in constants:
                        out.update(f"{p}::{name}" for p, _ in wildcard if may_have(p, name))
                elif name in in_file:
                    out.add(f"$unit::{name}")
            return out

        reads = meant(map(self._hier_root, sites.reads))
        writes = meant(map(self._root_name, sites.drives))
        sub.shared = SharedUse(
            tuple(sorted(reads | meant(map(self._hier_root, sites.skipped_reads)))),
            tuple(sorted(writes | meant(map(self._root_name, sites.skipped_drives)))),
            tuple(sorted(reads)),
            tuple(sorted(writes)),
            tuple(sorted(others.items())),
        )
        return sub.shared

    def _package_scope(self, package: TSNode) -> dict[str, list[_Subroutine]]:
        """The subroutines that the node *package* declares, by name."""
        prefix = f"{self._identifier(package)}."
        return {
            key.removeprefix(prefix): subs
            for key, subs in self._package_subs(package).items()
            if key.startswith(prefix)
        }

    def _constants_of(self, scope: TSNode) -> frozenset[str]:
        """The parameters and enum members that the package or file *scope* declares."""
        found: list[TSNode] = []
        self._find_all(scope, frozenset({"param_assignment", "enum_name_declaration"}), found)
        return frozenset(map(self._identifier, found))

    def _called_in(self, region: TSNode) -> list[_Callee]:
        """What the calls in the expression *region* mean: a subroutine of a package that
        the file does not make visible only if it uses a variable (#704). What is looked
        up in other files is noted on the unit."""
        out = [callee for _call, callee in self._known_calls(region, packages=False)]
        held, self._wanted = self._wanted, set()
        try:
            for _call, callee in self._known_calls(region):
                if not any(callee.sub is each.sub for each in out):
                    effects = self._sub_effects(callee.sub)
                    if effects.reads or effects.writes:
                        out.append(callee)
            self._unit_wanted |= self._wanted
        finally:
            self._wanted = held
        return out

    def _call_reads(self, region: TSNode, sure: bool = False) -> set[str]:
        """Unit signals the known subroutines called under *region* read; with
        *sure* only what a compile without defines reads."""
        out: set[str] = set()
        for callee in self._called_in(region):
            effects = self._sub_effects(callee.sub)
            if not sure:
                out |= effects.reads
            elif not callee.skipped:
                out |= effects.sure_reads
        return out

    def _called_reads(
        self, region: TSNode
    ) -> list[tuple[tuple[str, tuple[int, ...] | None], bool]]:
        """The names that the subroutines called under *region* read, each with where
        it is looked up (:meth:`_lookups`), and whether a compile without defines
        reads it (#575): those first."""
        out: dict[tuple[str, tuple[int, ...] | None], bool] = {}
        for callee in self._called_in(region):
            effects = self._sub_effects(callee.sub)
            for name in effects.reads:
                for where in self._lookups(name, [callee.sub], region):
                    sure = not callee.skipped and name in effects.sure_reads
                    out[name, where] = out.get((name, where), False) or sure
        return sorted(out.items(), key=lambda each: (not each[1], each[0][0], each[0][1] or ()))

    def _call_actuals(self, call: TSNode, callee: _Callee) -> dict[str, TSNode] | None:
        """Each formal of *callee* -> the actual expression *call* binds to it,
        or ``None`` unless every formal is bound exactly once (a default
        argument, an empty or unknown slot is not followed).

        A formal of a skipped `` `ifdef `` branch may be left out, and an
        input of one that is no bare net, or stands for another, is passed
        over (#510)."""
        out: dict[str, TSNode] = {}
        arguments = self._call_arguments(call, callee)
        for arg in sorted(arguments, key=lambda arg: arg.conditional):
            follow = not arg.conditional or (not arg.blank and self._bare_name(arg.node))
            if follow and not arg.blank and arg.formal and arg.formal.name not in out:
                out[arg.formal.name] = arg.node
            elif not arg.conditional or (
                arg.formal is not None and arg.formal.direction != "input"
            ):
                return None
        return out if all(f.conditional or f.name in out for f in callee.sub.ports) else None

    def _inline_call(self, call: TSNode, callee: _Callee, locals_: set[str]) -> _Inline | None:
        """How a clocked process inlines a call to task *callee* (#272), or
        ``None`` to keep the call's conservative ``logic`` facts.

        Inlined: a task statement whose declaration this file holds (this
        unit, a package or ``$unit``) or a package task of another file
        (#284), every argument a bare net, and a body of plain assignments
        and ``if``/``case``/loops (:meth:`_inline_body`). A net bound to a
        formal the body writes must not also be named another way. Then
        copy-in/copy-out is the same as renaming each formal to its actual."""
        sub = callee.sub
        if not callee.alone or not self._statement_call(call):
            return None
        checked = self._inline_body(sub)
        if checked is None:
            return None
        body, task_locals, writes, reads, free, skipped = checked
        # A name that the body imports itself is one of the package (#704).
        imported: dict[str, str] = {}
        for name in free if sub.decl is not None else ():
            if self._imported_inside(sub, name)[0]:
                meant = self._seen_in(sub, [name], frozenset())
                if len(meant) > 1:
                    return None
                imported[name] = meant.pop()
        free = {imported.get(name, name) for name in free}
        if any(self._lookups(name, [sub], call) != [None] for name in free):
            return None  # its names may mean other nets than the caller's (#476)
        actuals = self._call_actuals(call, callee)
        if actuals is None:
            return None
        rename = {formal: self._bare_name(expr) for formal, expr in actuals.items()}
        rename.update(imported)
        if sub.path:  # the nets of its own unit (#721)
            rename.update({name: _behind(sub.path, name) for name in free})
            free = {_behind(sub.path, name) for name in free}
        if not all(rename.values()) or free & locals_:
            return None
        directions = {name: way for name, way in sub.directions.items() if name in rename}
        written_actuals = [
            rename[formal]
            for formal, direction in directions.items()
            if direction != "input" and formal in writes | reads
        ]
        # A net the body writes through a formal is named no other way.
        for formal, direction in directions.items():
            if direction != "input":
                others = [rename[f] for f in directions if f != formal]
                if rename[formal] in others or rename[formal] in free:
                    return None
            elif rename[formal] in {rename.get(w, w) for w in writes}:
                return None
        if len(set(written_actuals)) != len(written_actuals):
            return None
        left_out = sub.directions.keys() - rename.keys()
        return _Inline(body, rename, task_locals | left_out, skipped)

    @staticmethod
    def _statement_call(call: TSNode) -> bool:
        """Whether *call* (a ``tf_call``, or the body of a ``pkg::t(...)``
        method call) is a whole subroutine-call statement."""
        node: TSNode | None = call
        if call.type == "method_call_body":
            node = call.parent
            if node is None or node.type != "method_call":
                return False
        elif call.type != "tf_call":
            return False
        parent = node.parent if node is not None else None
        return (
            parent is not None
            and parent.type == "subroutine_call"
            and parent.parent is not None
            and parent.parent.type == "subroutine_call_statement"
        )

    def _inline_body(self, sub: _Subroutine) -> _InlineBody | None:
        """The half of #272's checks that does not depend on the call, or ``None``.

        The body has no timing control, ``wait``, ``return``/``disable``,
        event trigger or call of its own (so no recursion). Input formals
        must not be assigned, output ones only with ``=`` and not read,
        ``inout``/``ref`` ones only with ``=``, and the task's own locals
        must not carry a value (their flow is not tracked). A package or
        ``$unit`` task may only touch its formals. Statements of `` `ifdef ``
        branches that a compile without defines skips are left out if they write
        nothing (#576). A body that fails only for the others is inlined without
        them, and they are told by what they move."""
        if not sub.inline:
            decl, found = sub.source, None
            skipped = [(node, self._moved(sub, node)) for node in self._skipped_statements(sub)]
            silent = [node for node, (writes, _reads) in skipped if not writes]
            if decl is not None:
                body = self._without(decl, silent) if silent else decl
                found = self._checked_body(sub, body, sub.skipped)
                if found is None and len(silent) < len(skipped):
                    body = self._without(decl, [node for node, _moved in skipped])
                    moved = tuple(moved for _node, moved in skipped if moved[0])
                    found = self._checked_body(sub, body, moved)
            sub.inline.append(found)
        return sub.inline[0]

    def _skipped_statements(self, sub: _Subroutine) -> list[TSNode]:
        """The statements, declarations and case items in the body of *sub* that a
        compile without defines that has *sub* skips; none if one of them has
        code that such a compile reads."""
        found: list[TSNode] = []

        def skipped(node: TSNode) -> bool:
            return not same_compile(sub.branches, self._branches(node))

        def whole(node: TSNode) -> bool:
            return skipped(node) and all(whole(child) for child in node.children)

        def walk(node: TSNode) -> bool:
            for child in node.children:
                if child.type in _SKIPPABLE_TYPES and skipped(child):
                    if not whole(child):
                        return False
                    found.append(child)
                elif not walk(child):
                    return False
            return True

        mapped = sub.source is not None and sub.source.id not in self._foreign
        body = self._child(sub.source, "task_body_declaration") if sub.source and mapped else None
        return found if body is not None and walk(body) else []

    def _without(self, decl: TSNode, nodes: Sequence[TSNode]) -> TSNode | None:
        """The declaration *decl* with blanks for *nodes*, parsed again."""
        start = decl.start_byte
        text = bytearray(self.source[start : decl.end_byte])
        for node in nodes:
            lo, hi = node.start_byte - start, node.end_byte - start
            text[lo:hi] = re.sub(rb"[^\n]", b" ", bytes(text[lo:hi]))
        inner = _decoded(bytes(text))
        found = self._parsed_declaration(f"package p;\n{inner}\nendpackage\n")
        if found is not None:
            self._foreign.add(found.id)
        return found

    def _moved(self, sub: _Subroutine, node: TSNode) -> Moved:
        """The names that the skipped statement *node* of *sub* writes and reads: an
        argument of a call in it that *sub* may write counts as both. Those that
        are arguments of *sub*, or signals its body can see."""
        body = self._child(sub.source, "task_body_declaration") if sub.source else None
        known = {*sub.directions, *(self._unit_names if sub.decl is not None else ())}
        known |= self._own_nets(sub)
        known -= self._local_decl_names(body) if body is not None else set()
        driven, only_written = self._only_written(self._assignments(node))
        writes = {self._root_name(n) for n in driven}
        idents: list[TSNode] = []
        self._collect_signal_idents(node, idents)
        reads = {self._hier_root(n) for n in idents if n.id not in only_written}
        calls: list[TSNode] = []
        self._find_all(node, frozenset({"tf_call", "method_call_body"}), calls)
        for call in calls:
            given: list[TSNode] = []
            self._collect_signal_idents(call, given)
            writes.update(map(self._hier_root, given))
        if sub.decl is not None:
            for _call, callee in self._known_calls(node):
                effects = self._sub_effects(callee.sub)
                writes |= effects.writes
                reads |= effects.reads
        inputs = {name for name, way in sub.directions.items() if way == "input"}
        moved, seen = writes & known - inputs, reads & known
        if sub.decl is not None and body is not None:
            own = self._own_names(sub, body)
            moved |= self._seen_in(sub, writes, own)
            seen |= self._seen_in(sub, reads, own)
        return tuple(sorted(moved)), tuple(sorted(seen))

    def _checked_body(
        self, sub: _Subroutine, source: TSNode | None, skipped: tuple[Moved, ...]
    ) -> _InlineBody | None:
        """:meth:`_inline_body` for the declaration *source* of *sub*."""
        if source is None or source.type != "task_declaration":
            return None
        body = self._child(source, "task_body_declaration")
        if body is None:
            return None
        blocked: list[TSNode] = []
        self._find_all(body, _NO_INLINE_TYPES, blocked)
        if any(self._member_object(call) is None for call in blocked):
            return None
        assignments = self._assignments(body)
        roots: list[TSNode] = []
        nonblocking: set[str] = set()
        for assignment in assignments:
            lvalue = self._child(assignment, "variable_lvalue", "net_lvalue")
            if lvalue is None:
                return None
            these: list[TSNode] = []
            self._lvalue_roots(lvalue, these)
            roots.extend(these)
            if assignment.type not in _BLOCKING_TYPES:
                nonblocking.update(self._root_name(n) for n in these)
        root_ids = self._only_written(assignments)[1]
        writes = {self._root_name(n) for n in roots}
        idents: list[TSNode] = []
        self._collect_signal_idents(body, idents)
        reads = {self._hier_root(n) for n in idents if n.id not in root_ids}
        task_locals = frozenset(self._local_decl_names(body))
        directions = sub.directions
        free = (writes | reads) - set(directions) - task_locals
        if (
            "" in writes | reads
            or reads & task_locals
            or (sub.decl is None and free - self._own_nets(sub))  # one of a package has none
        ):
            return None
        for formal, direction in directions.items():
            if formal in nonblocking or (direction == "input" and formal in writes):
                return None
            if direction == "output" and formal in reads:
                return None
        return _InlineBody(body, task_locals, writes, reads, free, skipped)

    def _own_nets(self, sub: _Subroutine) -> set[str]:
        """The nets of its own design unit that *sub* uses, called from outside."""
        if sub.home[:1] != "@":
            return set()
        use = self._own_use(sub)
        return {name[1:] for name in (*use.reads, *use.writes) if name[0] == "."}

    def _root_name(self, node: TSNode) -> str:
        """:meth:`_hier_root` of a written name, which may be a bare identifier. Of
        ``u.x`` as an ``assign`` target the grammar takes ``.x`` for a select."""
        if node.type in _IDENTIFIER_TYPES:
            behind, whole = node.next_sibling, node.parent
            if (
                whole is not None
                and whole.type == "net_lvalue"
                and behind is not None
                and behind.type == "constant_select"
                and self._child(behind, ".") is not None
                and (path := self._path(whole))
            ):
                return path
            return self._in_package(node, self._text(node))
        return self._hier_root(node)

    def _in_package(self, node: TSNode, name: str) -> str:
        """*name*, of the reference *node*: ``pk::v`` if a package is written before
        it (#573)."""
        scope = node.prev_sibling
        if scope is None or scope.type not in _SCOPE_TYPES:
            return self._local_name(node, name) if name in self._homonyms else name
        package = "".join(self._text(scope).split()).removesuffix("::")
        return f"{package}::{name}" if package not in ("local", "") else name

    def _package_item(self, node: TSNode) -> str:
        """``pk::v``, if *node* is such a name, alone or before a member
        (``pk::s.a``), which the grammar reads as the call of a method (#573).
        ``""`` for a call: with an argument list, or of a subroutine of this file."""
        scope = self._child(node, "primary", "class_type")
        if node.type != "method_call" or scope is None:
            return ""
        if scope.type == "class_type":
            words = scope.children
            if self._child(node, ".") is None or [c.type for c in words[1:2]] != ["::"]:
                return ""
            names = [self._text(c) for c in words if c.type in _IDENTIFIER_TYPES]
            return "::".join(names) if len(names) == 2 and len(words) == 3 else ""
        package, name = self._bare_name(scope), self._bare_method(node)
        if not package or not name or self._child(node, "::") is None:
            return ""
        return "" if f"{package}.{name}" in self._package_subs(node) else f"{package}::{name}"

    def _bare_method(self, node: TSNode) -> str:
        """The name behind the ``.`` or ``::`` of the method_call *node*, if nothing
        else is: no argument list, no built-in method."""
        body = self._child(node, "method_call_body")
        if body is None or any(c.type not in _IDENTIFIER_TYPES for c in body.children):
            return ""
        return self._text(body)

    def _inline_cond_reads(self, inline: _Inline) -> set[str]:
        """Names an inlined task body reads outside its assignments (its
        conditions, case selectors), as the caller's nets."""
        in_assign: set[int] = set()
        for assignment in self._statements(self._assignments(inline.body)):
            inner: list[TSNode] = []
            self._collect_signal_idents(assignment, inner)
            in_assign.update(n.id for n in inner)
        idents: list[TSNode] = []
        self._collect_signal_idents(inline.body, idents)
        return {
            inline.rename.get(name, name)
            for name in (self._hier_root(n) for n in idents if n.id not in in_assign)
            if name not in inline.locals_
        }

    # -- DPI-C foreign bindings (M8) --------------------------------------------------

    def _on_dpi(self, node: TSNode) -> None:
        """``import``/``export "DPI-C"`` → a FUNCTION/TASK node + FOREIGN_BINDS ref.

        An *import* declares an SV-side prototype that the linker binds to a
        C/C++ function definition (by the linkage name — the ``c_name =`` alias
        if present, else the SV name). An *export* makes an existing SV
        subprogram callable from C; its ref resolves locally to that subprogram.
        """
        self._count_subtree_errors(node)
        c_ident = self._child(node, "c_identifier")
        c_name = self._text(c_ident) if c_ident is not None else ""
        if self._child(node, "export") is not None:
            name = self._identifier(node)  # `export "DPI-C" function|task <name>;`
            if not name:
                return
            self.ir.unresolved_refs.append(
                UnresolvedRef(
                    edge_kind=EdgeKind.FOREIGN_BINDS,
                    src_id=self.scope.node_id,
                    target_name=name,
                    line_span=self._span(node),
                    attrs={"dpi_export": True, "linkage": "DPI-C", "c_identifier": c_name or None},
                    confidence=self._ref_confidence(node),
                )
            )
            return
        task_proto = self._child(node, "dpi_task_proto")
        proto = task_proto if task_proto is not None else self._child(node, "dpi_function_proto")
        if proto is None:
            return
        name_node = self._find_first(proto, "simple_identifier")
        name = self._text(name_node) if name_node is not None else ""
        if not name:
            return
        kind = NodeKind.TASK if task_proto is not None else NodeKind.FUNCTION
        prop = self._child(node, "dpi_function_import_property", "dpi_task_import_property")
        fn = self._new_node(
            kind,
            name,
            node,
            dpi_import=True,
            linkage="DPI-C",
            c_identifier=c_name or None,
            dpi_property=self._text(prop).strip() if prop is not None else None,
        )
        self.ir.unresolved_refs.append(
            UnresolvedRef(
                edge_kind=EdgeKind.FOREIGN_BINDS,
                src_id=fn.id,
                target_name=c_name or name,
                line_span=self._span(node),
                attrs={"linkage": "DPI-C"},
                confidence=self._ref_confidence(node),
            )
        )

    # -- instantiations ------------------------------------------------------------------

    def _on_bind(self, node: TSNode) -> None:
        """``bind core mon u(...);`` (#578): an INSTANCE that the unit ``core`` holds, in
        whichever file that is. Its names are looked up there, so nothing that the unit
        around the directive declares counts. The BINDS ref of the instance has what the
        directive names, and the scope it stands in, which an instance path starts at."""
        scope = self._child(node, "bind_target_scope", "bind_target_instance")
        listed = self._child(node, "bind_target_instance_list")
        if scope is None:
            self._visit_children(node)
            return
        instances = [
            without_comments(self._text(each)).strip()
            for each in (self._children(listed, "bind_target_instance") if listed else ())
        ]
        saved = self._unit_subs, self._unit_names, self._imports, self._copies
        nets, name = (self._block_nets, self._file_nets, self._unit_constants), self._unit_name
        target = without_comments(self._text(scope)).strip()
        self._bind = {
            "role": "bind",
            "target": target,
            "instances": instances or None,
            "scope": self.scope.node_id if len(self.scopes) > 1 else None,
            "scope_path": self.scope.path or None,
        }
        self._unit_subs, self._unit_names, self._imports = {}, frozenset(), ({}, set())
        self._copies, self._unit_name = UnitCopies(), ""
        self._block_nets = self._file_nets = self._unit_constants = frozenset()
        self.scopes.append(
            _Scope(node_id="", path=target, branches=self._branches(node), kind=NodeKind.MODULE)
        )
        try:
            self._visit_children(node)
        finally:
            self.scopes.pop()
            self._bind = None
            self._unit_subs, self._unit_names, self._imports, self._copies = saved
            self._block_nets, self._file_nets, self._unit_constants = nets
            self._unit_name = name

    def _on_interface_instantiation(self, node: TSNode) -> None:
        """An instance in an interface (#572), which the grammar has two nodes for."""
        self._on_instantiation(self._child(node, "interface_instantiation") or node)

    def _on_instantiation(self, node: TSNode) -> None:
        self._count_subtree_errors(node)
        target = self._identifier(node)
        if not target:
            return
        param_overrides = self._collect_param_overrides(node)
        # An instance inside an if/case generate exists only in some
        # elaborations (#198): the clock aliasing then does not follow the
        # whole-net copies of a module instantiated only that way.
        around = node.parent if self._bind is not None and node.parent is not None else node
        cond_generate = True if self._in_conditional_generate(around) else None
        genvars = self._loop_genvars(node)
        generate = self._generate_scopes(node)
        implicit = self._implicit_blocks(node) if generate and _has_unnamed(generate) else None
        loop_ranges = self._loop_ranges(node) if generate else None
        loop_exprs = self._loop_exprs(node) if generate else None
        strides = [_loop_stride(head) for head in self._loop_heads(node)] if generate else []
        loop_vars, loop_conds = self._loop_conds(node) if generate else (None, None)
        inst_params = [
            # And the `ifdef branches it is in (#487, #579, #539).
            [
                attrs["param_name"],
                str(attrs["value_text"]),
                *([attrs["branches"]] if "branches" in attrs else []),
            ]
            for attrs, _skipped in param_overrides
        ] or None
        for hier in self._children(node, *_INSTANCE_TYPES):
            name_node = self._child(hier, "name_of_instance")
            inst_name = self._identifier(name_node) if name_node is not None else ""
            if not inst_name and hier.type == "udp_instance":
                # Only a primitive may go without a name: named as a gate is.
                inst_name = f"{target}@{self._origin(hier).line}"
            if not inst_name:
                continue
            # An instance array's dimensions (``u[3:0]``, #328): its element
            # ``u[0]`` is a cell an SDC object may name.
            dims = (
                "".join(self._text(d) for d in self._children(name_node, "unpacked_dimension"))
                if name_node is not None
                else ""
            )
            inst = self._new_node(
                NodeKind.INSTANCE,
                inst_name,
                hier,
                target=target,
                cond_generate=cond_generate,
                array=dims or None,
                generate=generate,
                loop_ranges=loop_ranges,
                loop_exprs=loop_exprs,
                loop_strides=strides if any(strides) else None,
                loop_vars=loop_vars,
                loop_conds=loop_conds,
                param_overrides=inst_params,
                implicit_blocks=implicit,
                loop_nets=self._loop_nets(hier, generate),
            )
            self.ir.unresolved_refs.append(
                UnresolvedRef(
                    edge_kind=EdgeKind.INSTANTIATES,
                    src_id=inst.id,
                    target_name=target,
                    line_span=self._span(hier),
                    confidence=self._ref_confidence(hier),
                )
            )
            for override, skipped in param_overrides:
                self.ir.unresolved_refs.append(
                    UnresolvedRef(
                        edge_kind=EdgeKind.PARAMETERIZES,
                        src_id=inst.id,
                        target_name=target,
                        line_span=self._span(hier),
                        attrs=dict(override),
                        confidence=(
                            CONFIDENCE_AMBIGUOUS if skipped else self._ref_confidence(hier)
                        ),
                    )
                )
            self._collect_connections(hier, inst, target, genvars)

    def _collect_param_overrides(self, node: TSNode) -> list[tuple[dict[str, object], bool]]:
        """The attrs of each parameter override of an instantiation, and whether
        it is in a skipped `` `ifdef `` branch (#487, #539)."""
        outer = self._branches(node)

        def override(
            name: str | None, position: int | None, value: str, at: TSNode
        ) -> tuple[dict[str, object], bool]:
            attrs: dict[str, object] = {
                "param_name": name,
                "position": position,
                "value_text": value,
            }
            here = own_branches(outer, self._branches(at))
            if here:
                attrs["branches"] = stored_branches(here)
            return attrs, is_skipped(here)

        delay = self._child(node, "delay2")  # `cap #(4) u (q[2], clk);` (#569)
        if delay is not None:
            values = self._children(delay, "mintypmax_expression", "delay_value")
            return [override(None, at, self._text(value), value) for at, value in enumerate(values)]
        pva = self._child(node, "parameter_value_assignment")
        assignments = (
            self._child(pva, "list_of_parameter_value_assignments") if pva is not None else None
        )
        if assignments is None:
            return []
        overrides: list[tuple[dict[str, object], bool]] = []
        position = 0
        for child in assignments.children:
            if child.type == "named_parameter_assignment":
                expr = self._child(child, "param_expression")
                if self._ordered_name(child):  # #735
                    if expr is not None:
                        overrides.append(override(None, position, self._text(expr), expr))
                        position += 1
                    continue
                value = self._text(expr) if expr is not None else ""
                overrides.append(override(self._identifier(child), None, value, child))
            elif child.type == "ordered_parameter_assignment":
                overrides.append(override(None, position, self._text(child), child))
                position += 1
        return overrides

    def _add_scope(self, node: TSNode, attrs: dict[str, object]) -> None:
        """Say in *attrs* in which generate blocks of its unit *node* is (#476),
        nothing outside any: ``generate`` and ``implicit_blocks``, and
        ``blocks``, a number per block, outermost first, that tells it from
        the others of the unit. A label does not: both arms of an ``if`` may
        have the same one. The numbers count the blocks as they are met, so
        they do not depend on where in the file the text is."""
        path = self._block_path(node)
        if not path:
            return
        if "generate" not in attrs:  # an INSTANCE brings its own
            generate = self._generate_scopes(node)
            attrs["generate"] = generate
            if generate and _has_unnamed(generate):
                attrs["implicit_blocks"] = self._implicit_blocks(node)
        attrs["blocks"] = path

    def _block_path(self, node: TSNode) -> list[int]:
        """The numbers of the generate blocks around *node* in its unit,
        outermost first (:meth:`_add_scope`)."""
        blocks: list[tuple[int, int]] = []
        parent = node.parent
        while parent is not None and parent.type not in _UNIT_DECL_TYPES:
            if parent.type == "generate_block" and not _chain_block(parent):
                blocks.append((parent.start_byte, parent.end_byte))
            parent = parent.parent
        if not blocks:
            return []
        numbers = self._block_numbers[parent.start_byte if parent is not None else -1]
        return [numbers.setdefault(b, len(numbers) + 1) for b in reversed(blocks)]

    def _branches_in_block(self, node: TSNode | None) -> list[list[Any]]:
        """The `` `ifdef `` branches *node* is in that the generate block around
        it, or its unit, is not in: there is a compile that has the one without
        the other, in which the names in the block mean something else."""
        parent = node.parent if node is not None else None
        while parent is not None and parent.type not in _UNIT_DECL_TYPES:
            if parent.type == "generate_block" and not _chain_block(parent):
                break
            parent = parent.parent
        if node is None or parent is None:
            return []
        return self._own_branches(node, self._branches(parent))

    def _generate_scopes(self, node: TSNode) -> list[str] | None:
        """The generate blocks enclosing *node* in its unit, outermost first
        (the INSTANCE ``generate`` attr): each block's label (``""`` when
        unnamed), with ``[]`` appended for the body of a generate ``for``
        loop, so an SDC cell path (``gen_blk[0].u_sync``) can be checked
        against it in pass 2. ``None`` outside any generate block."""
        out: list[str] = []
        parent = node.parent
        while parent is not None and parent.type not in _UNIT_DECL_TYPES:
            if parent.type == "generate_block":
                if _chain_block(parent):
                    parent = parent.parent
                    continue
                ident = self._child(parent, *_IDENTIFIER_TYPES)
                label = self._text(ident).strip() if ident is not None else ""
                loop = parent.parent is not None and parent.parent.type == "loop_generate_construct"
                out.append(label + ("[]" if loop else ""))
            parent = parent.parent
        return out[::-1] or None

    def _implicit_blocks(self, node: TSNode) -> list[str] | None:
        """The names IEEE 1800 §27.6 gives the unnamed generate blocks
        enclosing *node* (the INSTANCE ``implicit_blocks`` attr, #393): one
        entry per scope of its ``generate`` attr, outermost first,
        ``genblk<n>`` for an unnamed block and ``""`` for a named one.
        ``<n>`` is the position of the block's generate construct among the
        generate constructs of its scope (named or not; a construct directly in
        an ``if`` or ``case``, as in ``else if``, is part of that one), with
        leading zeros added while that name is one the scope declares. ``None``
        when every block is named."""
        out: list[str] = []
        parent = node.parent
        while parent is not None and parent.type not in _UNIT_DECL_TYPES:
            if parent.type == "generate_block":
                if _chain_block(parent):
                    parent = parent.parent
                    continue
                ident = self._child(parent, *_IDENTIFIER_TYPES)
                label = self._text(ident).strip() if ident is not None else ""
                out.append("" if label else self._genblk_name(parent))
            parent = parent.parent
        return out[::-1] if any(out) else None

    def _genblk_name(self, block: TSNode) -> str:
        """``genblk<n>`` for the unnamed generate block *block* (§27.6, #393)."""
        construct: TSNode | None = block.parent
        while construct is not None and construct.type not in _GENERATE_CONSTRUCTS:
            construct = construct.parent
        if construct is None:
            return "genblk"
        # A chained ``else if`` (a construct alone in a chain block) is
        # numbered as the ``if`` or ``case`` it is in.
        while construct.parent is not None and _chain_block(construct.parent):
            outer: TSNode | None = construct.parent.parent
            while outer is not None and outer.type not in _GENERATE_CONSTRUCTS:
                outer = outer.parent
            if outer is None:
                break
            construct = outer
        scope = construct.parent
        while scope is not None and scope.type == "generate_region":
            scope = scope.parent
        if scope is None:
            return "genblk"
        starts, names = self._genblk_scope_of(scope)
        number = (
            str(starts.index(construct.start_byte) + 1) if construct.start_byte in starts else ""
        )
        name = f"genblk{number}"
        while name in names:
            number = f"0{number}"
            name = f"genblk{number}"
        return name

    def _loop_nets(self, inst: TSNode, generate: list[str] | None) -> dict[str, int] | None:
        """The names in the instance *inst*'s connections that a generate
        block declares inside a ``for`` loop, each iteration its own (the
        INSTANCE ``loop_nets`` attr, #416): each with the number of scopes
        of its *generate* attr, outermost first, down to the declaring one.
        ``None`` outside any loop, so an empty dict says there are none."""
        if not generate or not any(scope.endswith("[]") for scope in generate):
            return None
        declared: list[frozenset[str]] = []  # per scope, innermost first
        parent = inst.parent
        while parent is not None and parent.type not in _UNIT_DECL_TYPES:
            if parent.type == "generate_block" and not _chain_block(parent):
                declared.append(self._genblk_scope_of(parent)[1])
            parent = parent.parent
        # Not the instance's own name, nor what an attribute names (#577).
        connections = without_attributes(self._text(inst)).partition("(")[2]
        return loop_nets(generate, declared[::-1], connections)

    def _genblk_scope_of(self, scope: TSNode) -> tuple[list[int], frozenset[str]]:
        """:meth:`_genblk_scope`, memoised."""
        key = (scope.start_byte, scope.end_byte)
        held = self._genblk_scopes.get(key)
        if held is None:
            held = self._genblk_scope(scope)
            self._genblk_scopes[key] = held
        return held

    def _genblk_scope(self, scope: TSNode) -> tuple[list[int], frozenset[str]]:
        """The generate constructs of the scope *scope* (a design unit or a
        generate block), by start byte in order, and the names it declares:
        its named blocks' labels, its instances and its parameters, nets and
        variables (best effort, for §27.6's leading zeros, #393)."""
        starts: list[int] = []
        names: set[str] = set()
        items = list(scope.children)
        while items:
            item = items.pop(0)
            if item.type == "generate_region":
                items[0:0] = list(item.children)
                continue
            if item.type in _GENERATE_CONSTRUCTS:
                starts.append(item.start_byte)
            stack = [item]
            while stack:
                cur = stack.pop()
                if cur.type == "generate_block":
                    ident = self._child(cur, *_IDENTIFIER_TYPES)
                    if ident is not None:
                        names.add(self._text(ident).strip())
                    if not _chain_block(cur):
                        continue
                if cur.type in _DECLARED_NAME_TYPES:
                    ident = self._child(cur, *_IDENTIFIER_TYPES)
                    if ident is not None:
                        names.add(self._text(ident).strip())
                stack.extend(c for c in cur.children if c.is_named)
        return starts, frozenset(names)

    def _loop_ranges(self, node: TSNode) -> list[list[int] | None] | None:
        """The index range ``[low, high]`` of each generate ``for`` loop
        enclosing *node* in its unit, outermost first, one per ``[]`` scope
        of its ``generate`` attr (the INSTANCE ``loop_ranges`` attr, #349):
        ``None`` for a loop that is not ``i = A; i < B; i++`` (or ``<=``,
        ``>``, ``>=``, ``--``, ``+= 1``, ``= i + 1``) with integer literals
        ``A`` and ``B``, or that runs no iteration. ``None`` when no loop's
        bounds are known."""
        out = [_loop_range(head) for head in self._loop_heads(node)]
        return out if any(out) else None

    def _loop_heads(self, node: TSNode) -> list[str]:
        """The header of each generate ``for`` loop around *node*, outermost first."""
        out: list[str] = []
        parent = node.parent
        while parent is not None and parent.type not in _UNIT_DECL_TYPES:
            loop = parent.parent
            if (
                parent.type == "generate_block"
                and loop is not None
                and loop.type == "loop_generate_construct"
            ):
                out.append(self._text_before(parent, loop))
            parent = parent.parent
        return out[::-1]

    def _loop_exprs(self, node: TSNode) -> list[list[str] | None] | None:
        """Symbolic bound specs ``[a_expr, op, b_expr, dir]`` for enclosing
        generate ``for`` loops whose bounds are not plain integer literals
        (#370), outermost first, parallel to ``loop_ranges``."""
        out = [_loop_expr(head) for head in self._loop_heads(node)]
        return out if any(out) else None

    def _loop_conds(self, node: TSNode) -> tuple[list[str] | None, list[str] | None]:
        """Loop variables and enclosing ``if``/``case``-generate condition
        expressions for an SV instantiation inside at least one ``for``-generate
        loop (#371), outermost first. Both are ``None`` outside a loop, the
        conditions outside a conditional generate, too."""
        loop_vars: list[str] = []
        conds: list[str] = []
        child = node
        parent = node.parent
        while parent is not None and parent.type not in _UNIT_DECL_TYPES:
            if parent.type == "loop_generate_construct":
                init = self._child(parent, "genvar_initialization")
                ident = self._child(init, *_IDENTIFIER_TYPES) if init is not None else None
                loop_vars.append(self._text(ident).strip() if ident is not None else "")
            elif parent.type == "if_generate_construct":
                cond = self._child(parent, "constant_expression")
                if cond is not None:
                    arms = [
                        c for c in parent.children if c.is_named and c.start_byte > cond.end_byte
                    ]
                    ctext = self._text(cond).strip()
                    if arms and child == arms[0]:
                        conds.append(f"({ctext})")
                    elif len(arms) >= 2 and child == arms[1]:
                        conds.append(f"!({ctext})")
            elif parent.type == "case_generate_construct":
                sel = self._child(parent, "constant_expression")
                if sel is not None and child.type == "case_generate_item":
                    stext = self._text(sel).strip()
                    exprs = self._children(child, "constant_expression")
                    if exprs:
                        parts = [f"(({stext}) == ({self._text(e).strip()}))" for e in exprs]
                        conds.append(" || ".join(parts))
                    else:
                        other_parts: list[str] = []
                        for item in self._children(parent, "case_generate_item"):
                            if item == child:
                                continue
                            for e in self._children(item, "constant_expression"):
                                other_parts.append(f"(({stext}) == ({self._text(e).strip()}))")
                        if other_parts:
                            conds.append(f"!({' || '.join(other_parts)})")
            child = parent
            parent = parent.parent
        return loop_vars[::-1] or None, conds[::-1] if loop_vars and conds else None

    def _loop_genvars(self, node: TSNode) -> frozenset[str]:
        """Loop variables of the generate ``for`` loops enclosing *node* (#224)."""
        out: set[str] = set()
        parent = node.parent
        while parent is not None and parent.type not in _UNIT_DECL_TYPES:
            if parent.type == "loop_generate_construct":
                init = self._child(parent, "genvar_initialization")
                ident = self._child(init, *_IDENTIFIER_TYPES) if init is not None else None
                if ident is not None:
                    out.add(self._text(ident))
            parent = parent.parent
        return frozenset(out)

    def _fixed_genvars(
        self,
        site: TSNode,
        lvalue: TSNode | None,
        expr: TSNode,
        data: Container[str],
        stands: Mapping[str, str] | None = None,
    ) -> frozenset[str]:
        """The names in an index of the assignment of *expr* at *site* that select
        one fixed part per iteration (#749): the variables of the generate loops
        around it, if each net of *data* it reads is another part, or another net,
        in each iteration. One that all iterations read (``o[g] <= m;``) fans out to
        several registers, so there the variables count as an index like any other,
        as they do in a task, whose arguments may hide them. *stands* says what the
        variables of the process in the selects are there (:meth:`_stands_for`).
        """
        genvars = self._loop_genvars(site) - self._block_nets
        if not genvars or self._inline_frame is not None:
            return frozenset()
        roots: list[TSNode] = []
        if lvalue is not None:
            self._lvalue_roots(lvalue, roots)
        targets = {_with_values(self._part_of(node), stands or {}) for node in roots}
        idents: list[TSNode] = []
        self._collect_signal_idents(expr, idents)
        for node in idents:
            name = self._hier_root(node)
            if name not in data:
                continue
            part = _with_values(self._part_of(node), stands or {})
            if genvars.issubset(_WORD_RE.findall(part)) and (
                part in targets or _STEP_SELECT_RE.fullmatch(part)
            ):
                continue
            if name not in self._block_nets or not self._in_iteration(site, name):
                return frozenset()
        return genvars

    def _note_loop_parts(
        self,
        site: TSNode,
        lvalue: TSNode | None,
        expr: TSNode,
        data: Container[str],
        stands: Mapping[str, str],
        locals_: Container[str],
    ) -> None:
        """Add to :attr:`_loop_parts` the parts of nets that the assignment of *expr* at
        *site* reads and writes. Arguments as in :meth:`_fixed_genvars`; *locals_* hide
        other names."""
        genvars = self._loop_genvars(site)
        if self._loop_parts is None or not genvars:
            return
        if self._inline_frame is not None or not genvars.isdisjoint(self._block_nets):
            self._loop_parts = None
            return
        roots: list[TSNode] = []
        idents: list[TSNode] = []
        if lvalue is not None:
            self._lvalue_roots(lvalue, roots)
        self._collect_signal_idents(expr, idents)
        nets = [(self._root_name(node), node) for node in roots]
        nets += [(name, node) for node in idents if (name := self._hier_root(node)) in data]
        for name, node in nets:
            text = self._part_of(node)
            hidden = set(_WORD_RE.findall(text)) - stands.keys()
            if any(word in locals_ or word in self._homonyms for word in hidden):
                self._loop_parts = None
                return
            self._loop_parts.setdefault(name, set()).add(_with_values(text, stands))

    def _loop_index_facts(self, proc: Node, site: TSNode) -> None:
        """Record in ``attrs["loop_parts"]`` what pass 2 needs to tell whether the
        variables of the generate loops around *site*, which :meth:`_fixed_genvars` left
        in an index of *proc*, select other bits in each iteration (#773): the parts of
        the ``nets`` it reads or writes, and the ``loops`` (:meth:`_loop_facts`)."""
        genvars = self._loop_genvars(site)
        held = self._loop_parts
        if not held or genvars.isdisjoint(n for fact in proc.attrs["assigns"] for n in fact[3]):
            return
        loops = self._loop_facts(site, " ".join([*genvars, *held]))
        if loops is None:
            return
        strides = loops.get("strides") or [None] * len(loops["vars"])
        if not all(map(any, zip(loops["ranges"], loops["exprs"], strides, strict=True))):
            return
        constants = genvars | self._plain_constants(site)
        texts = [_SELECTED_MEMBER_RE.sub("", text) for parts in held.values() for text in parts]
        texts += [spec[at] for spec in loops["exprs"] if spec for at in (0, 2)]
        texts += [spec[at] for spec in strides if spec for at in (0, 2, 4)]
        if not constants.issuperset(_WORD_RE.findall(" ".join(texts))):
            return
        loops["conds"] = [
            cond for cond in loops.get("conds", ()) if constants.issuperset(_WORD_RE.findall(cond))
        ]
        nets = {name: sorted(parts) for name, parts in sorted(held.items())}
        proc.attrs["loop_parts"] = {"nets": nets, "loops": loops}

    def _plain_constants(self, site: TSNode) -> frozenset[str]:
        """The parameters of the unit around *site* that no generate block, process or
        subroutine of it declares again."""
        unit = site.parent
        while unit is not None and unit.type not in _UNIT_DECL_TYPES:
            unit = unit.parent
        if unit is None:
            return frozenset()
        found: list[TSNode] = []
        self._find_all(unit, frozenset({"param_assignment"}), found)
        plain: set[str] = set()
        hidden: set[str] = set()
        for node in found:
            at = node.parent
            while at is not None and at.id != unit.id and at.type not in _HIDING_TYPES:
                at = at.parent
            (plain if at is not None and at.id == unit.id else hidden).add(self._identifier(node))
        return frozenset(plain - hidden)

    def _in_iteration(self, site: TSNode, name: str) -> bool:
        """Whether *name* at *site* is a net that the innermost generate loop around
        it declares, so that each iteration has its own."""
        parent = site.parent
        while parent is not None and parent.type not in _UNIT_DECL_TYPES:
            if parent.type == "generate_block":
                names, inner = self._unit_signal_names(parent)
                if name in names - inner:
                    return True
            if parent.type == "loop_generate_construct":
                return False
            parent = parent.parent
        return False

    def _collect_connections(
        self, hier: TSNode, inst: Node, target: str, genvars: frozenset[str] = frozenset()
    ) -> None:
        connections = self._child(hier, "list_of_port_connections")
        listed = connections.children if connections is not None else []
        if hier.type == "udp_instance":
            listed = []
            for child in hier.children:
                if child.type == "ERROR" and not self._text(child).strip(", \t\r\n"):
                    listed += child.children  # the comma behind a blank
                elif child.type not in ("name_of_instance", "(", ")"):
                    listed.append(child)
        elif connections is None:
            return
        attrs: dict[str, object]
        outer = self._branches(hier)
        listed, named = self._by_style(listed)
        if not named or listed:

            def conditional_in(child: TSNode) -> bool:
                return is_skipped(own_branches(outer, self._branches(child)))

            ordered = [c for c in listed if c.type in _ORDERED_TYPES]
            alone = bool(named) and all(map(conditional_in, ordered))
            slots = self._ordered_slots(
                listed,
                _ORDERED_TYPES if named else _CONNECTION_TYPES,
                # The compile without defines may read the named ones (#735).
                (lambda _child: True) if alone else conditional_in,
            )
            compiles: list[Branches] = []
            branched = bool(named) or any(conditional for _node, _text, conditional in slots)
            for position, (node, text, conditional) in enumerate(slots):
                confidence = CONFIDENCE_AMBIGUOUS if conditional else self._ref_confidence(hier)
                attrs = {
                    "port_name": None,
                    "position": position,
                    "wildcard": False,
                    "expr_text": text,
                }
                if conditional:
                    here = own_branches(outer, self._branches(node))
                    if not is_skipped(here):  # a blank before a selected comma
                        here = (BranchTest("", True, False),)
                    attrs["branches"] = stored_branches(here)
                    if text and here not in compiles:  # once for all in that branch
                        compiles.append(here)
                        attrs["compile"] = self._places(listed, slots, outer, here)
                elif branched and (here := own_branches(outer, self._branches(node))):
                    attrs["branches"] = stored_branches(here)  # #639
                self._connection_ref(node, inst, target, attrs, confidence, genvars)
        own = [own_branches(outer, self._branches(self._behind_attributes(c))) for c in named]
        branched = any(map(is_skipped, own))
        if listed or any(self._child(child, ".*") is not None for child in named):
            branched = any(own)  # the `.*` connects what the other compile does not (#720)
        for child, here in zip(named, own, strict=True):
            if self._child(child, ".*") is not None:
                attrs = {
                    "port_name": None,
                    "position": None,
                    "wildcard": True,
                    "expr_text": ".*",
                }
            else:
                expr = self._child(child, "expression")
                port_name = self._identifier(child)
                if expr is not None:
                    expr_text = self._text(expr)
                elif self._child(child, "(") is not None:
                    expr_text = ""  # `.name()` — explicitly open
                else:
                    expr_text = port_name  # `.name` shorthand: like-named signal
                attrs = {
                    "port_name": port_name,
                    "position": None,
                    "wildcard": False,
                    "expr_text": expr_text,
                }
            if branched and here:  # #639
                attrs["branches"] = stored_branches(here)
            confidence = self._ref_confidence(self._behind_attributes(child))
            self._connection_ref(child, inst, target, attrs, confidence, genvars)

    def _by_style(self, children: Sequence[TSNode]) -> tuple[list[TSNode], list[TSNode]]:
        """The ordered connections among the *children* of a list, with their commas,
        and the named ones. Only one compile's branch may have ordered ones beside the
        named ones of another (#735): each stands as the expression of an
        :data:`ORDERED_NAME`, a blank as nothing."""
        named: list[TSNode] = []
        ordered: list[TSNode] = []
        comma: TSNode | None = None  # between two branches
        for child in children:
            if child.type == "," and self._stands_between_branches(child):
                comma = child
                continue
            style = named if child.type == "named_port_connection" else ordered
            if style is named and self._ordered_name(child):
                style = ordered
            if comma is not None:
                if style is ordered:  # none in front of a named one, which goes
                    ordered.append(comma)
                comma = None
            if style is ordered and child.type == "named_port_connection":
                ordered += self._children(child, "expression")
            else:
                style.append(child)
        if not named:
            return ordered, named
        used = [self._branches(child) for child in ordered if child.type in _ORDERED_TYPES]
        used = list(dict.fromkeys(used))
        listed = [c for c in ordered if any(same_compile(u, self._branches(c)) for u in used)]
        return listed, named

    def _ordered_name(self, node: TSNode) -> bool:
        """Whether *node* is an entry with the name :data:`ORDERED_NAME` (#735)."""
        return self.source.startswith(f".{ORDERED_NAME}".encode(), node.start_byte) or (
            self._child(node, "attribute_instance") is not None
            and (dot := self._child(node, ".")) is not None
            and self.source.startswith(f".{ORDERED_NAME}".encode(), dot.start_byte)
        )

    def _ordered_slots(
        self,
        children: Sequence[TSNode],
        kinds: Sequence[str],
        conditional: Callable[[TSNode], bool],
    ) -> list[tuple[TSNode, str, bool]]:
        """The connections of a positional list, or the arguments of a call by
        position (#510), nodes of a type of *kinds* among *children*: ``(node,
        expression, conditional)`` in source order. *conditional* tells what a
        compile without defines skips.

        A blank (``cap u(clk, , d)``) leaves its port open (LRM §23.3.2.1). The
        grammar has no node for it, so it is read off the commas (#508) and gets
        an empty expression, as ``.en()`` has. In both-branches mode the blanks
        are those of the list without its skipped `` `ifdef `` branches, and,
        as connections of a skipped branch, those only the whole text has.
        """
        slots: list[tuple[TSNode, str, bool]] = []
        # Whether a connection stands behind the last comma: of the whole text,
        # and of the list a compile without defines reads.
        filled = selected_filled = False
        selected_comma = False
        broken = False  # what fills the place is a syntax error
        last: TSNode | None = None
        for item in children:
            if item.type == "," and self._stands_between_branches(item):
                filled = broken = False  # no compile reads it
                continue
            last = child = self._behind_attributes(item)
            selected = not conditional(child)
            if child.type == ",":
                if selected and not selected_filled:
                    slots.append((child, "", False))
                elif not filled:
                    slots.append((child, "", True))
                filled = broken = False
                if selected:
                    selected_filled, selected_comma = False, True
                continue
            ordered = item.type in kinds
            if ordered and broken:
                slots.pop()
            if ordered or not filled:
                text = self._text(child)
                slots.append((child, "" if text == _OPEN_CONNECTION else text, not selected))
                broken = not ordered
            filled = True
            selected_filled = selected_filled or selected
        if last is not None:  # a list that ends with a comma ends with a blank
            if selected_comma and not selected_filled:
                slots.append((last, "", False))
            elif not filled:
                slots.append((last, "", True))
        return slots

    def _places(
        self,
        children: Sequence[TSNode],
        slots: Sequence[tuple[TSNode, str, bool]],
        outer: Sequence[BranchTest],
        here: Branches,
    ) -> list[int | None]:
        """The connections that the compile that reads the branch *here* has in
        the list of *children*, each as its position in *slots*; None for a blank
        (#579)."""
        position = {node.id: at for at, (node, text, _) in enumerate(slots) if text}
        places: list[int | None] = [None]
        for item in children:
            child = self._behind_attributes(item)
            branches = own_branches(outer, self._branches(child))
            if branches != here and not same_compile(here, branches):
                continue
            if child.type != ",":
                places[-1] = position.get(child.id, places[-1])
            elif not self._stands_between_branches(child):
                places.append(None)
        return places

    def _stands_between_branches(self, comma: TSNode) -> bool:
        """Whether *comma* is a :data:`BRANCH_COMMA` (#579)."""
        start = comma.start_byte
        return self.source.startswith(BRANCH_COMMA.encode(), start)

    def _behind_attributes(self, node: TSNode) -> TSNode:
        """What the attributes of the connection *node* stand in front of (#577):
        its expression, or the dot of a named one. They are no part of it, nor
        is the `` `ifdef `` branch they are in. *node* itself if it has none."""
        if self._child(node, "attribute_instance") is None:
            return node
        return self._child(node, "expression", ".", ".*") or node

    def _connection_facts(self, node: TSNode, genvars: frozenset[str]) -> dict[str, Any]:
        """The ``expr_facts`` of a port connection whose actual is an expression
        (#520), what a continuous assign of it to the port would record:
        ``op`` (as in ``attrs["assigns"]``), the ``data`` and ``index``
        names, and its ``elements``, ``select_drops`` and ``parts`` when it has any.
        Empty for a plain name, an open port and an expression without names."""
        expr = node if node.type == "expression" else self._child(node, "expression")
        if node.type == "output_terminal":
            expr = self._as_expression(node)
        if expr is None or _WORD_RE.fullmatch(self._text(expr).strip()):
            return {}
        op, data, index = self._rhs_facts(expr)
        reads = set(data) - genvars
        used = set(index) - genvars
        if not reads and not used:
            return {}
        facts: dict[str, Any] = {"op": op, "data": sorted(reads), "index": sorted(used)}
        called = self._call_reads(expr)
        if shared := sorted(n for n in called - self._unit_names if "::" not in n):
            facts["called"] = shared  # of a package, or a constant (#704)
        if elements := self._element_reads(expr, reads - called, set(genvars)):
            facts["elements"] = elements
        idents: list[TSNode] = []
        self._collect_signal_idents(expr, idents)
        picks: dict[tuple[str, str], list[TSNode]] = {}
        self._pick_points(expr, picks)
        if drops := self._select_drops(picks, idents, set(), called | genvars):
            facts["select_drops"] = drops
        parts: _Parts = {}
        for ident in idents:
            self._add_part(parts, self._hier_root(ident), ident, genvars)
        for name in called:
            self._add_part(parts, name, None)
        if held := _known_parts(parts):
            facts["parts"] = {"r": held}
        return facts

    def _called_lookups(self, node: TSNode) -> dict[str, list[list[int] | None]]:
        """Where the names are looked up that the functions called in the port
        connection *node* read, for those that are not only looked up where the
        connection is (#476): ``None`` for there, where the actual says it too."""
        out: dict[str, list[list[int] | None]] = {}
        if self._block_nets:
            subs = [callee.sub for _call, callee in self._known_calls(node, packages=False)]
            idents: list[TSNode] = []
            self._collect_signal_idents(node, idents)
            said = {self._hier_root(ident) for ident in idents}
            for name in sorted(self._call_reads(node)):
                found = self._lookups(name, subs, node)
                if found != [None]:
                    if name in said and None not in found:
                        found.insert(0, None)
                    out[name] = [None if where is None else list(where) for where in found]
        return out

    def _as_expression(self, node: TSNode) -> TSNode | None:
        """The text of the lvalue *node* parsed as an expression (#569)."""
        text, unit = self._text(node), self._holder(node)
        key = unit.start_byte, text
        if key not in self._expressions:
            code = f"module m; assign x = {text}\n; endmodule".encode()
            _source, tree = _parsed(_extern_parser(), code)
            expr = self._find_first(tree.root_node, "expression", max_depth=8)
            self._expressions[key] = expr
            if expr is not None:
                holder = self._holder(expr)
                seen: _Declared = {}
                for name in self._names_of(unit):
                    if (where := self._seen(unit, name)) is not None:
                        seen[name] = {None: where[1]}
                self._declared_in[holder.id] = holder, seen
        return self._expressions[key]

    def _connection_ref(
        self,
        node: TSNode,
        inst: Node,
        target: str,
        attrs: dict[str, object],
        confidence: float,
        genvars: frozenset[str],
    ) -> None:
        if genvars and "[" in str(attrs["expr_text"]):
            used = sorted(genvars.intersection(_WORD_RE.findall(str(attrs["expr_text"]))))
            if used:
                attrs["genvars"] = used
        if facts := self._connection_facts(node, genvars):
            attrs["expr_facts"] = facts
            if lookups := self._called_lookups(node):
                attrs["call_blocks"] = lookups
        self.ir.unresolved_refs.append(
            UnresolvedRef(
                edge_kind=EdgeKind.CONNECTS,
                src_id=inst.id,
                target_name=target,
                line_span=self._span(node),
                attrs=attrs,
                confidence=confidence,
            )
        )

    # -- imports -------------------------------------------------------------------------

    def _on_import(self, node: TSNode) -> None:
        self._count_subtree_errors(node)
        for item in self._children(node, "package_import_item"):
            idents = self._children(item, *_IDENTIFIER_TYPES)
            if not idents:
                continue
            package = self._text(idents[0])
            symbol = self._text(idents[1]) if len(idents) > 1 else "*"
            self.ir.unresolved_refs.append(
                UnresolvedRef(
                    edge_kind=EdgeKind.IMPORTS,
                    src_id=self.scope.node_id,
                    target_name=package,
                    line_span=self._span(item),
                    attrs={"symbol": symbol},
                    confidence=self._ref_confidence(item),
                )
            )

    def _on_export(self, node: TSNode) -> None:
        """What a package hands on of those it imports (LRM 26.6), as ``exports`` of
        its node: ``[package, symbol]``, each ``*`` for all."""
        holder = next((n for n in self.ir.nodes if n.id == self.scope.node_id), None)
        if holder is None or holder.kind is not NodeKind.PACKAGE:
            return
        items = [
            [self._text(c) for c in self._children(item, *_IDENTIFIER_TYPES)]
            for item in self._children(node, "package_import_item")
        ]
        if not items:  # ``export *::*``
            items = [
                [ref.target_name, str(ref.attrs["symbol"])]
                for ref in self.ir.unresolved_refs
                if ref.edge_kind is EdgeKind.IMPORTS and ref.src_id == holder.id
            ]
        held = {tuple(each) for each in holder.attrs.get("exports", ())}
        held |= {(pkg, *(names or ["*"])) for pkg, *names in items if pkg}
        holder.attrs["exports"] = [list(each) for each in sorted(held)]

    # -- dataflow (M5) -------------------------------------------------------------

    def _dataflow_ref(
        self,
        kind: EdgeKind,
        src_id: str,
        name: str,
        ts_node: TSNode,
        confidence: float | None = None,
        **attrs: object,
    ) -> None:
        """A scoped ref: pass 2 resolves *name* in the enclosing unit."""
        self.ir.unresolved_refs.append(
            UnresolvedRef(
                edge_kind=kind,
                src_id=src_id,
                target_name=name,
                line_span=self._span(ts_node),
                attrs={k: v for k, v in attrs.items() if v is not None},
                confidence=(
                    min(confidence, self._ref_confidence(ts_node))
                    if confidence is not None
                    else self._ref_confidence(ts_node)
                ),
            )
        )

    def _hier_root(self, node: TSNode) -> str:
        """The net the reference *node* names: the first name of a (possibly
        dotted) hierarchical_identifier where the unit declares it (``s`` of
        ``s.a``), else all of the hierarchical name (``p.q``, #571), or ``pk::v``
        (#573). In an index the grammar takes ``.q[0]`` of ``p.q[0]`` for a select."""
        if node.type == "method_call":
            return self._package_item(node) or self._called_path(node)
        ident = self._child(node, *_IDENTIFIER_TYPES)
        if ident is None:
            return ""
        at = ident if ident.prev_sibling is not None else node  # ``w[pk::K]``: beside it
        root = self._in_package(at, self._text(ident))
        if root != self._text(ident):
            return root
        behind, whole = node.next_sibling, node.parent
        if node.type == "constant_primary":  # ``assign w[p.q] = d;``, ``m[p.q].x``
            behind, whole = self._child(node, "constant_select"), node
        if (
            whole is not None
            and behind is not None
            and behind.type in ("select", "constant_select")
            and self._child(behind, ".") is not None
        ):
            return self._path(whole) or root
        return root if self._child(node, ".") is None else self._path(node) or root

    def _path(self, node: TSNode) -> str:
        """The hierarchical name that *node* writes, as pass 1 stores it, without
        ``$root`` and the name of the unit it is in: ``top.a`` in ``top`` is ``a``.
        The first name alone if that is no scope but a variable, a parameter, an
        argument: the innermost that *node* sees decides."""
        steps = hier_steps(without_comments(self._text(node)).strip().removeprefix("$root."))
        if not steps:
            return ""
        self._note_indices(node, steps)
        own = steps[0].name == self._unit_name and not steps[0].selects and len(steps) > 1
        if own and self._seen(node, steps[0].name) is None:
            seen = self._seen(node, steps[1].name)
            if seen is not None and seen[0] is not None:
                return hier_name(steps)  # a block around has another one: the link knows
            steps = steps[1:]
        if len(steps) > 1 and (seen := self._seen(node, steps[0].name)) and not seen[1]:
            return steps[0].name
        return hier_name(steps)

    def _note_indices(self, node: TSNode, steps: Sequence[HierStep]) -> None:
        """Note the names in the indices of *steps* that a block, a loop or a subroutine
        around *node* declares: a parameter of the unit with that name is not meant."""
        for name in _WORD_RE.findall(" ".join(step.selects for step in steps)):
            if (seen := self._seen(node, name)) is not None and seen[0] is not None:
                self._index_locals.setdefault(self._unit_name, set()).add(name)

    def _called_path(self, node: TSNode) -> str:
        """The hierarchical name that the grammar reads as the call of a method:
        ``(p.q)``, ``v[p.q]``. ``""`` for the call of one, and for a member of a
        variable of the unit."""
        if self._child(node, ".") is None or not self._bare_method(node):
            return ""
        path = self._path(node)
        first = self._child(node, "primary", "class_type")
        if is_hier_name(path) or not path or first is None:
            return path if is_hier_name(path) else ""
        steps = hier_steps(without_comments(self._text(first)).strip().removeprefix("$root."))
        return path if steps and steps[0].name == self._unit_name else ""  # ``top.a_q`` in ``top``

    def _seen(self, node: TSNode, name: str) -> tuple[_Extent, bool] | None:
        """The innermost declaration of *name* that *node* sees in its design unit or
        package, or in the file outside of these: where that is, and whether a
        hierarchical name may start at it. A member of a struct is none, nor is what
        another block or subroutine declares."""
        around = [
            (where, path)
            for where, path in self._names_of(node).get(name, {}).items()
            if where is None or where[0] <= node.start_byte < where[1]
        ]
        return max(around, key=lambda held: held[0] or (-1, 0), default=None)

    def _names_of(self, node: TSNode) -> _Declared:
        """What the design unit or package of *node* declares, or the file outside."""
        holder = self._holder(node)
        if holder.id not in self._declared_in:
            names: _Declared = {}
            todo: list[tuple[TSNode, _Extent]] = [(child, None) for child in holder.children]
            while todo:
                at, where = todo.pop()
                if at.type in _HOLDER_TYPES:
                    continue
                inside = (at.start_byte, at.end_byte) if at.type in _NAME_SCOPES else where
                todo += [(child, inside) for child in at.children]
                path = at.type in _PATH_TYPES
                if at.type not in _NAMING_TYPES and not path:
                    continue
                idents = self._children(at, *_IDENTIFIER_TYPES)
                if at.type in _LAST_NAME_TYPES:  # behind the name of its type
                    idents = idents[-1:]
                loop = at.parent if at.type == "generate_block" else None
                if loop is not None and loop.type == "loop_generate_construct":
                    where = self._extent_around(loop)  # the label is seen outside the loop
                path = path or self._may_be_bus(at)
                for ident in idents:
                    held = names.setdefault(self._text(ident), {})
                    held[where] = held.get(where, False) or path
            # With the node, whose id another one may get when it goes.
            self._declared_in[holder.id] = holder, names
        return self._declared_in[holder.id][1]

    @staticmethod
    def _extent_around(node: TSNode) -> _Extent:
        """The extent of the innermost of :data:`_NAME_SCOPES` around *node*."""
        parent = node.parent
        while parent is not None and parent.type not in _HOLDER_TYPES:
            if parent.type in _NAME_SCOPES:
                return parent.start_byte, parent.end_byte
            parent = parent.parent
        return None

    def _may_be_bus(self, port: TSNode) -> bool:
        """Whether the declaration *port* may be of an interface port (#572): it has a
        type that is one name (``bif``, ``bif.m``, ``interface``) and no direction. The
        link knows what the name means."""
        if port.type == "net_decl_assignment":  # ``bif b;`` of a port in the header
            names = port.parent
            if names is None or names.parent is None or port.child_count > 1:
                return False
            return (
                names.parent.type == "net_declaration"
                and self._child(names.parent, *_IDENTIFIER_TYPES) is not None
                and self._text(port) in self._listed_ports(port)
            )
        if port.type != "ansi_port_declaration":
            return False
        if self._child(port, "interface_port_header") is not None:
            return True
        header = self._child(port, "variable_port_header", "net_port_header")
        if header is None and self._child(port, "port_direction") is None:
            before = port.prev_named_sibling  # ``bif.m a, b``
            while before is not None and before.type != "ansi_port_declaration":
                before = before.prev_named_sibling
            return before is not None and self._may_be_bus(before)
        return (
            header is not None
            and self._child(header, "port_direction") is None
            and _WORD_RE.fullmatch(text := self._text(header).strip()) is not None
            and text not in _BUILT_IN_TYPES
        )

    def _listed_ports(self, node: TSNode) -> set[str]:
        """The names in the port list of a non-ANSI header of the unit of *node*."""
        unit = self._holder(node)
        header = next((c for c in unit.children if c.type.endswith("_nonansi_header")), None)
        ports = self._child(header, "list_of_ports") if header is not None else None
        return {self._identifier(p) for p in self._children(ports, "port")} if ports else set()

    @staticmethod
    def _holder(node: TSNode) -> TSNode:
        """The design unit or package around *node*, else the root."""
        while node.parent is not None and node.type not in _HOLDER_TYPES:
            node = node.parent
        return node

    def _collect_signal_idents(
        self, node: TSNode, out: list[TSNode], skip: frozenset[str] = frozenset()
    ) -> None:
        """hierarchical_identifier nodes under *node* that name signals.

        Skips subroutine callee names and the ``pkg::`` of a package item;
        system-task names and macro usages never produce
        hierarchical_identifier nodes, so they are excluded structurally. What
        a method is called on is read, also where the grammar only takes a
        member for a method: ``(s.a)``, ``v[s.a]``, ``s.next`` (#620).
        A run-time index the grammar takes for a constant is a
        ``constant_primary`` node of its name (:meth:`_collect_index_idents`).
        *skip* prunes whole subtrees (e.g. a body walk skipping its event
        controls, which the clock/reset extraction handles).
        """
        if node.type in skip:
            return
        if node.type == _FORCE_TYPE and self._child(node, "release", "deassign") is not None:
            return  # neither a read nor a write
        if node.type == "hierarchical_identifier":
            out.append(node)
            for child in self._children(node, "constant_bit_select"):
                self._collect_index_idents(child, out)
            return
        if node.type == "net_lvalue":
            for child in node.children:
                if child.type == "constant_select":
                    self._collect_index_idents(child, out)
                else:
                    self._collect_signal_idents(child, out, skip)
            return
        if node.type == "tf_call":
            skip_callee = True
            for child in node.children:
                if skip_callee and child.type == "hierarchical_identifier":
                    skip_callee = False
                    if child.named_child_count > 1 and self._hier_root(child) in self._unit_names:
                        # ``h.get(x)``: *h*, unless it is an instance
                        self._collect_signal_idents(child, out)
                    continue
                self._collect_signal_idents(child, out, skip)
            return
        if node.type == "method_call":
            if self._package_item(node):
                out.append(node)
                node = node.children[-1]  # the arguments of ``pk::s.f(x)``
            elif self._called_path(node):
                out.append(node)
                for child in self._children(node, "primary"):  # ``b`` of ``top.m[b].x``
                    self._collect_method_index(child, out)
                return
            on_object = self._child(node, ".") is not None  # else ``pkg::``
            for child in node.children:
                if child.type == "method_call_body" or (on_object and child.type == "primary"):
                    self._collect_signal_idents(child, out, skip)
            return
        for child in node.children:
            self._collect_signal_idents(child, out, skip)

    def _collect_method_index(self, whole: TSNode, out: list[TSNode]) -> None:
        """The names in the indices of *whole*, what a method is called on."""
        for child in whole.children:
            if child.type == "select":
                self._collect_signal_idents(child, out)
            elif child.type == "hierarchical_identifier":
                for index in self._children(child, "constant_bit_select"):
                    self._collect_index_idents(index, out)

    def _collect_index_idents(self, node: TSNode, out: list[TSNode]) -> None:
        """The names in the select *node* of an ``assign`` target (``w[i]``) or
        before a member (``s[i].a``), which the grammar parses as constant
        expressions (#623). A range (``[3:K]``) and the width of an indexed one
        are constants, and so are the names :meth:`_is_constant_name` knows."""
        if node.type == "constant_range":
            return
        if node.type in ("hierarchical_identifier", "tf_call", "method_call"):
            self._collect_signal_idents(node, out)
            return
        for child in node.children:
            if child.type in ("+:", "-:"):
                return
            if node.type == "constant_primary" and child.type in _IDENTIFIER_TYPES:
                if not self._is_constant_name(node, self._text(child)):
                    out.append(node)
            else:
                self._collect_index_idents(child, out)

    def _is_constant_name(self, node: TSNode, name: str) -> bool:
        """Whether *name* at *node* is the variable of a generate loop, or comes
        from an imported package: the unit declares no such signal, and its
        text parses. A parameter of the unit is left to pass 2."""
        if name in self._loop_genvars(node):
            return True
        if name in self._unit_names:
            return False
        explicit, wildcard = self._imports
        if not wildcard and name not in explicit:
            return False
        unit: TSNode | None = node
        while unit is not None and unit.type not in _UNIT_DECL_TYPES:
            unit = unit.parent
        return unit is not None and not unit.has_error

    def _member_object(self, node: TSNode) -> TSNode | None:
        """What the member *node* selects belongs to (``s`` of ``(s.a)``), when
        the grammar reads it as the call of a method ``a`` (#620); else None.

        A call has an argument list, or the name of a built-in method, which is
        logic (``v.or``, ``state.next``): a member of such a name is taken for one.
        """
        node = self._sole_call(node)
        if node.type != "method_call" or self._child(node, ".") is None:
            return None
        return self._child(node, "primary") if self._bare_method(node) else None

    @staticmethod
    def _sole_call(node: TSNode) -> TSNode:
        """The call that is all of the expression *node*, else *node* or a part of it."""
        while (
            node.type in ("function_subroutine_call", "subroutine_call", "constant_function_call")
            and node.named_child_count == 1
        ):
            node = node.named_children[0]
        return node

    def _lvalue_roots(self, lvalue: TSNode, out: list[TSNode]) -> None:
        """Driven root-identifier nodes of an lvalue (concats recurse;
        identifiers inside selects are reads, collected separately)."""
        nested = self._children(lvalue, "net_lvalue", "variable_lvalue")
        if nested:
            for inner in nested:
                self._lvalue_roots(inner, out)
            return
        stream = self._child(lvalue, "streaming_concatenation")
        if stream is not None:
            self._stream_roots(stream, out)
            return
        hier = self._child(lvalue, "hierarchical_identifier")
        if hier is not None:
            out.append(hier)
            return
        ident = self._child(lvalue, *_IDENTIFIER_TYPES)
        if ident is not None:
            out.append(ident)

    def _stream_roots(self, stream: TSNode, out: list[TSNode]) -> None:
        """What the streaming target *stream* (``{<<8{a, b[1]}}``) drives (#660)."""
        for parts in self._children(stream, "stream_concatenation"):
            for part in self._children(parts, "stream_expression"):
                expr = self._child(part, "expression")
                if expr is not None:
                    self._expr_lvalue_roots(expr, out)

    def _find_all(self, node: TSNode, types: frozenset[str], out: list[TSNode]) -> None:
        if node.type in types:
            out.append(node)
        for child in node.children:
            self._find_all(child, types, out)

    def _assignments(self, region: TSNode) -> list[TSNode]:
        """The assignments under *region*, ``s++`` among them (#660)."""
        found: list[TSNode] = []
        self._find_all(region, _ASSIGNMENT_TYPES, found)
        return [node for node in found if self._is_assignment(node)]

    def _is_assignment(self, node: TSNode) -> bool:
        """Whether *node*, of :data:`_ASSIGNMENT_TYPES`, writes a design signal: not
        the start of a ``for`` loop, whose step or body writes its variable, too."""
        parent = node.parent
        return node.type != "variable_assignment" or (
            parent is not None
            and parent.parent is not None
            and (parent.type == _FORCE_TYPE or parent.parent.type == "continuous_assign")
        )

    # -- variables that the loops of several processes share (#750) ---------

    def _loop_variables(
        self, body: TSNode, calls: Sequence[tuple[TSNode, _Callee, _CallFlow]], own: set[str]
    ) -> frozenset[str]:
        """The variables declared outside of *body*, a process or the body of a
        subroutine, that a ``for`` loop in it always sets before *body* reads them
        (``integer i;`` of the module). It sees no value of another process in them.

        That holds where each mention of the name is in the loop (behind its
        initialization), or behind it in the same block, in the compiles that have
        the loop. Not where *body* may wait in between or its *calls* use the
        variable, too, nor for a non-blocking write or a ``force``. *own* are the names
        that *body* declares.
        """
        if _SHARED_LOOP_RE.search(self._text(body)) is None or body.has_error:
            return frozenset()
        found: list[TSNode] = []
        self._find_all(body, frozenset({"loop_statement"}), found)
        loops: dict[str, set[int]] = {}
        begins: set[int] = set()
        for loop in found:
            begun: list[TSNode] = []
            if (start := self._child(loop, "for_initialization")) is not None:
                self._find_all(start, frozenset({"variable_assignment"}), begun)
            for assignment in begun:
                lvalue = self._target(assignment)
                for name in self._whole_targets(lvalue) if lvalue is not None else ():
                    loops.setdefault(name, set()).add(loop.id)
                    self._note_idents(lvalue, begins)
        taken = set(own)
        for _call, _callee, flow in calls:
            taken |= flow.effects.reads | flow.effects.writes
            taken.update(map(self._root_name, flow.driven))
        for name in taken.intersection(loops):
            del loops[name]
        if not loops or self._may_pause(body, calls):
            return frozenset()
        others: list[TSNode] = []
        self._find_all(body, frozenset({"nonblocking_assignment"}), others)
        for name in {self._root_name(n) for n in self._only_written(others)[0]} & loops.keys():
            del loops[name]
        mentions: list[TSNode] = []
        self._find_all(body, frozenset(_IDENTIFIER_TYPES), mentions)
        for mention in mentions:
            name = self._text(mention)
            if (
                name in loops
                and mention.id not in begins
                and not self._behind_loop(mention, body, loops[name])
            ):
                del loops[name]
        return frozenset(loops)

    def _note_idents(self, node: TSNode | None, out: set[int]) -> None:
        idents: list[TSNode] = []
        if node is not None:
            self._find_all(node, frozenset(_IDENTIFIER_TYPES), idents)
        out.update(ident.id for ident in idents)

    def _behind_loop(self, mention: TSNode, body: TSNode, loops: set[int]) -> bool:
        """Whether one of *loops* has always begun when *body* comes to *mention*."""
        inner = mention
        while inner.id != body.id and (outer := inner.parent) is not None:
            if outer.type == _FORCE_TYPE:
                return False
            before = [outer] if inner.type != "for_initialization" else []
            if outer.type in _SEQUENCE_TYPES:
                for statement in outer.children:
                    if statement.id == inner.id:
                        break
                    while statement.type in _STATEMENT_TYPES and statement.named_child_count == 1:
                        statement = statement.named_children[0]
                    before.append(statement)
            for loop in before:
                if loop.id in loops:
                    here = self._branches(mention)
                    if all(test in here for test in self._branches(loop)):
                        return True
            inner = outer
        return False

    def _may_pause(self, body: TSNode, calls: Sequence[tuple[TSNode, _Callee, _CallFlow]]) -> bool:
        """Whether another process may run while *body* does: at a wait, or in a task
        that is not known to have none. The event control that starts an ``always``
        is no such wait, nor is the delay of a non-blocking assignment."""
        known: dict[int, list[_Subroutine]] = {}
        for call, callee, _flow in calls:
            known.setdefault(call.id, []).append(callee.sub)
        start = None
        if body.type == "always_construct":
            start = self._find_first(body, "event_control", max_depth=4)
        todo = [body]
        while todo:
            node = todo.pop()
            if node.type == "nonblocking_assignment" or node == start:
                continue
            if node.type in _PAUSE_TYPES:
                return True
            if node.type == "subroutine_call_statement":
                called: list[TSNode] = []
                self._find_all(node, frozenset({"tf_call", "method_call_body"}), called)
                for call in called:
                    if not all(map(self._never_pauses, known.get(call.id, [None]))):
                        return True
            todo += node.children
        return False

    def _never_pauses(self, sub: _Subroutine | None) -> bool:
        """Whether *sub* is a function, or a task that neither waits nor calls one."""
        if sub is None or sub.source is None or sub.skipped:
            return False
        if sub.source.type == "function_declaration":
            return True
        held: list[TSNode] = []
        self._find_all(sub.source, _PAUSE_TYPES | {"tf_call", "method_call_body"}, held)
        return not held

    def _target(self, assignment: TSNode) -> TSNode | None:
        return self._child(assignment, "variable_lvalue", "net_lvalue")

    def _only_written(self, assignments: Iterable[TSNode]) -> tuple[list[TSNode], set[int]]:
        """The driven root nodes of *assignments* (:meth:`_lvalue_roots`), and
        the ids of those that are not read, too, as the ``s`` of ``s++`` is."""
        roots: list[TSNode] = []
        written: set[int] = set()
        for assignment in assignments:
            lvalue = self._target(assignment)
            if lvalue is None:
                continue
            these: list[TSNode] = []
            self._lvalue_roots(lvalue, these)
            roots.extend(these)
            if assignment.type != "inc_or_dec_expression":
                written.update(n.id for n in these)
        return roots, written

    @staticmethod
    def _statements(assignments: Iterable[TSNode]) -> list[TSNode]:
        """*assignments* without a ``s++`` inside an expression (``if (s++ > 3)``),
        which that expression reads."""
        return [
            node
            for node in assignments
            if node.type != "inc_or_dec_expression"
            or (node.parent is not None and node.parent.type in ("blocking_assignment", "for_step"))
        ]

    def _find_homonyms(self, body: TSNode) -> dict[str, list[tuple[int, int]]]:
        """The variables of the process *body* that share their name with another one of
        it, or with what the name means in the rest of *body* (#767): name -> the extents
        that see each. Those of loops alone count as one."""
        extents: dict[str, set[tuple[int, int]]] = {}
        shared: set[str] = set()
        decls: list[TSNode] = []
        self._find_all(
            body,
            frozenset({"variable_decl_assignment", "for_variable_declaration", "loop_variables"}),
            decls,
        )
        for decl in decls:
            around = decl.parent
            while around is not None and around.type not in _NAME_SCOPES and around.id != body.id:
                around = around.parent
            if around is None:
                continue
            extent = around.start_byte, around.end_byte
            for ident in self._children(decl, *_IDENTIFIER_TYPES):
                held = extents.setdefault(name := self._text(ident), set())
                if held - {extent} and decl.type == "variable_decl_assignment":
                    shared.add(name)
                held.add(extent)
        if extents:
            mentions: list[TSNode] = []
            self._find_all(body, frozenset({"hierarchical_identifier"}), mentions)
            for node in mentions:
                name = self._text(node.children[0]) if node.children else ""
                if name in extents and not any(
                    lo <= node.start_byte < hi for lo, hi in extents[name]
                ):
                    shared.add(name)
        return {name: sorted(extents[name]) for name in shared}

    def _local_name(self, node: TSNode, name: str) -> str:
        """What stands for *name*, one of :attr:`_homonyms`, at *node*: a name of its own
        for each variable of the process, *name* for what they hide."""
        around = [lo for lo, hi in self._homonyms[name] if lo <= node.start_byte < hi]
        return f"{name}#{max(around)}" if around else name

    def _local_decl_names(self, body: TSNode) -> set[str]:
        """Names declared inside a procedural body (for-loop variables,
        automatic locals) — excluded from the unit-scoped dataflow refs."""
        decls: list[TSNode] = []
        self._find_all(
            body,
            frozenset(
                {
                    "variable_decl_assignment",
                    "net_decl_assignment",
                    "for_variable_declaration",
                    "loop_variables",
                }
            ),
            decls,
        )
        names: set[str] = set()
        for decl in decls:
            for ident in self._children(decl, *_IDENTIFIER_TYPES):
                names.add(self._text(ident))
        return names

    def _statement_dataflow(self, proc: Node, body: TSNode, clocked: bool = False) -> set[str]:
        """Emit DRIVES/READS refs from the assignments under *body*; returns
        the names read. *clocked*: an edge-sensitive process, whose transfer
        facts resolve blocking assignments in statement order (#261), and
        whose package task calls are followed when they inline (#284)."""
        self._wanted = set()
        self._homonyms = self._find_homonyms(body)
        try:
            return self._process_dataflow(proc, body, clocked)
        finally:
            self._homonyms = {}

    def _process_dataflow(self, proc: Node, body: TSNode, clocked: bool) -> set[str]:
        assignments = self._assignments(body)
        # Calls to subroutines this unit declares (#239): an output/inout actual
        # is driven, and the callee's own reads/writes of unit signals are the
        # caller's.
        known = self._known_calls(body, packages=False)
        if proc.attrs.get("style") != "continuous_assign":
            known = self._known_calls(body)
        else:
            known += [
                (call, c)
                for call, c in self._known_calls(body)
                if not any(call.id == at.id and c.sub is each.sub for at, each in known)
                and any(self._sub_effects(c.sub))
            ]
        calls = [(call, c, self._call_flow(call, c)) for call, c in known]
        if self._wanted:
            proc.attrs["task_calls"] = sorted(self._wanted)
        sites = self._sites(body, calls)
        # As the text says them, and as the names of the nodes.
        spelled = self._local_decl_names(body)
        self._own_loops = self._loop_variables(body, calls, spelled)
        locals_ = spelled - self._homonyms.keys()
        locals_.update(f"{name}#{lo}" for name, held in self._homonyms.items() for lo, _hi in held)

        emitted: set[tuple[EdgeKind, str, tuple[int, ...] | None]] = set()

        def emit(
            kind: EdgeKind,
            name: str,
            site: TSNode,
            role: str,
            callee: bool = False,
            confidence: float | None = None,
            where: tuple[int, ...] | None = None,
        ) -> None:
            if not name or (name in locals_ and not callee) or (kind, name, where) in emitted:
                return
            emitted.add((kind, name, where))
            blocks = None if where is None else list(where)
            self._dataflow_ref(kind, proc.id, name, site, confidence, role=role, blocks=blocks)

        def emit_effects(
            kind: EdgeKind, names: Iterable[str], call: TSNode, sub: _Subroutine, conf: float | None
        ) -> None:
            for name in sorted(names):
                for where in self._lookups(name, [sub], body):
                    emit(kind, name, call, "call", callee=True, confidence=conf, where=where)

        for node in sites.drives:
            emit(EdgeKind.DRIVES, self._root_name(node), node, "lhs")
        for node in sites.reads:
            name = self._hier_root(node)
            emit(EdgeKind.READS, name, node, "loop" if name in self._own_loops else "rhs")
        for call, callee, flow in calls:
            if not callee.skipped:
                emit_effects(EdgeKind.DRIVES, flow.effects.sure_writes, call, callee.sub, None)
                emit_effects(EdgeKind.READS, flow.effects.sure_reads, call, callee.sub, None)
        # What only a declaration of a skipped branch moves (#575).
        maybe = CONFIDENCE_AMBIGUOUS
        for node in sites.skipped_drives:
            emit(EdgeKind.DRIVES, self._root_name(node), node, "lhs", confidence=maybe)
        for node in sites.skipped_reads:
            emit(EdgeKind.READS, self._hier_root(node), node, "rhs", confidence=maybe)
        for call, callee, flow in calls:
            emit_effects(EdgeKind.DRIVES, flow.effects.writes, call, callee.sub, maybe)
            emit_effects(EdgeKind.READS, flow.effects.reads, call, callee.sub, maybe)
        for call, callee, flow in calls:
            for name in sorted(flow.effects.loops):
                for where in self._lookups(name, [callee.sub], body):
                    emit(EdgeKind.READS, name, call, "loop", callee=True, where=where)
        # From here on they are like the variables that the loops declare (#750).
        locals_ |= self._own_loops
        words = set(_WORD_RE.findall(self._text(body)))
        if "loops" not in proc.attrs and not words.isdisjoint(self._loop_genvars(body)):
            proc.attrs["index_loops"] = self._loop_facts(body, " ".join(words))
        self._inner_loops = self._find_inner_loops(body, spelled)
        spelled |= self._own_loops
        # The parts of each net that it takes (#632), with those of the skipped
        # declarations: they may be the ones that are compiled.
        variable = self._not_constant(proc, body, spelled)
        written: _Parts = {}
        read: _Parts = {}
        for node in [*sites.drives, *sites.skipped_drives]:
            self._add_part(written, self._root_name(node), node, variable, True)
        for node in [*sites.reads, *sites.skipped_reads]:
            self._add_part(read, self._hier_root(node), node, variable, True)
        for _call, _callee, flow in calls:
            for name in flow.effects.writes:
                self._add_part(written, name, None)
            for name in flow.effects.reads:
                self._add_part(read, name, None)
        self._read_in = {}
        for kind, name, where in emitted:
            if kind is EdgeKind.READS:
                self._read_in.setdefault(name, set()).add(where)
        reads = set(self._read_in)
        self._loop_parts = {}
        made: dict[str, _Source] = {}
        facts: set[tuple[str, str, tuple[str, ...], tuple[str, ...]]] = set()
        # #272: a clocked process walks a task it calls as if written in place.
        # Of several it may mean, each is a branch of the walk (#575).
        walked: dict[int, list[_Inline | None]] = {}
        placed: set[tuple[int, int]] = set()
        if clocked:
            for call, callee, _flow in calls:
                each = walked.setdefault(call.id, [] if not callee.skipped else [None])
                each.append(self._inline_call(call, callee, spelled))
                if each[-1] is not None:
                    placed.add((call.id, id(callee.sub)))
        walked = {at: each for at, each in walked.items() if any(each)}
        inlines = [inline for each in walked.values() for inline in each if inline is not None]
        followed = self._followed_variables(body, assignments, locals_) if clocked else {}
        lost: set[str] = set()
        if clocked and (inlines or any(a.type in _BLOCKING_TYPES for a in assignments) or followed):
            # #261: a read after a blocking assignment sees its value, not a register.
            self._inlines, self._inline_blocking = walked, set()
            self._followed, self._followed_made = followed, set()
            try:
                self._blocking_walk(body, {}, locals_ - followed.keys(), facts)
            finally:
                self._inlines, self._followed = {}, {}
            if followed:
                kept = locals_ - followed.keys()
                alone = {fact for a in assignments for fact in self._assign_facts(a, kept)}
                facts |= self._followed_made
                facts, lost = _without_variables(facts, followed.keys(), alone)
            blocking = {
                lhs
                for a in assignments
                if a.type in _BLOCKING_TYPES
                for lhs, *_rest in self._assign_facts(a, locals_)
            } | self._inline_blocking
            if blocking:
                proc.attrs["blocking"] = sorted(blocking)
        else:
            if not clocked:  # there, a condition does not make all that it guards logic
                made = self._made_of(body, assignments, calls, locals_, variable)
                if made:
                    self._loop_parts = None
            for assignment in assignments:
                facts.update(self._facts_through(assignment, locals_, made))
        # A call's outputs (and the callee's writes) depend on its inputs and
        # on what the callee reads (#239): ``logic``, conservatively all of them.
        for inline in inlines:
            for writes, seen in inline.skipped:  # code its body lacks (#576)
                names = [
                    {inline.rename.get(n, n) for n in held if n not in inline.locals_} - locals_
                    for held in (writes, seen)
                ]
                facts.update((name, "logic", tuple(sorted(names[1])), ()) for name in names[0])
        for call, callee, flow in calls:
            if (call.id, id(callee.sub)) in placed:
                continue  # its body's facts are in place (#272)
            lhs = {self._root_name(n) for n in flow.driven} - locals_
            lhs |= flow.effects.writes
            lhs.discard("")
            if not lhs:
                continue
            placed.add((call.id, id(callee.sub)))
            src = tuple(sorted(_through(flow.data, made).keys() - locals_ | flow.effects.reads))
            idx = tuple(sorted(_through(flow.selects, made).keys() - locals_))
            facts.update((name, "logic", src, idx) for name in lhs)
        # Register-transfer facts for synchronizer recognition (#190): one
        # ``[lhs, op, data roots, index roots]`` per assigned root, ``op`` being
        # ``copy`` / ``gray`` / ``logic``, or ``invert`` / ``not`` (#606, see
        # :meth:`_inversion`). Lists, so cached IRs round-trip.
        proc.attrs["assigns"] = [
            [lhs, op, list(data), list(index)] for lhs, op, data, index in sorted(facts)
        ]
        self._loop_index_facts(proc, body)
        held = lost
        if clocked:
            held |= self._local_reads(assignments, calls, inlines, locals_, followed.keys())
        if held:
            proc.attrs["local_reads"] = sorted(held)
        self._note_copies(proc, assignments, clocked, spelled, inlines)
        if shifts := {part for a in assignments if (part := self._shifted(a))}:
            proc.attrs["shifts"] = sorted(shifts)
        # Names read outside every assignment: conditions, case selectors.
        in_assign: set[int] = set()
        open_calls = {c.id for c, callee, _ in calls if (c.id, id(callee.sub)) not in placed}
        for region in [
            *self._statements(assignments),
            *(call for call, *_ in calls if call.id not in open_calls),
        ]:
            inner: list[TSNode] = []
            self._collect_signal_idents(region, inner)
            in_assign.update(n.id for n in inner)
        idents: list[TSNode] = []
        self._collect_signal_idents(body, idents, skip=frozenset({"event_control"}))
        if not clocked:  # in `made`
            in_assign.update(n.id for value in self._first_values(body) for n in self._names(value))
        first = [value for value in followed.values() if value is not None]
        in_assign.update(n.id for value in first for n in self._names(value))
        cond = {self._hier_root(n) for n in idents if n.id not in in_assign}
        cond = _through(cond, made).keys() - locals_
        cond |= self._loop_sources(assignments) - locals_
        for inline in inlines:
            cond |= self._inline_cond_reads(inline) - locals_
        # What a callee reads in a condition (``if (f())``) is a condition read.
        for call, callee, flow in calls:
            if (call.id, id(callee.sub)) not in placed and not self._inside(call, assignments):
                cond |= flow.effects.reads
        proc.attrs["cond_reads"] = sorted(cond - {""})
        if not (clocked or calls or proc.attrs["cond_reads"]):
            self._record_moves(proc, body, assignments, spelled)
            self._record_copies(proc, assignments, variable)
        parts: dict[str, Any] = {"r": _known_parts(read), "w": _known_parts(written)}
        texts = {text for part in (read, written) for held in part.values() for text in held}
        words = set(_WORD_RE.findall(" ".join(texts)))
        bounds = dict(pair for loop in self._inner_loops for pair in loop.vars.values())
        if bounds := {key: spec for key, spec in bounds.items() if key in words}:
            proc.attrs["inner_loops"] = bounds
        # ``w = '0; w[1] = a;`` names all of ``w`` and a part of it.
        some = any(parts.values()) or any(any(held) for held in written.values())
        if not clocked and some and (len(facts) > 1 or bounds):
            entries = [
                e for a in assignments for e in self._part_entries(a, locals_, variable, made)
            ]
            for _call, _callee, flow in calls:
                outs = {self._root_name(n) for n in flow.driven} | flow.effects.writes
                taken = _through(flow.data | flow.selects, made)
                sources = {
                    n: sorted(taken.get(n) or {""})
                    for n in sorted(taken.keys() - locals_ | flow.effects.reads)
                }
                entries += [[name, [""], sources] for name in sorted(outs - locals_ - {""})]
            parts["a"] = entries
        if any(parts.values()):
            proc.attrs.setdefault("parts", {}).update({k: p for k, p in parts.items() if p})
        picks: dict[tuple[str, str], list[TSNode]] = {}
        self._pick_points(body, picks)
        called = {name for *_, flow in calls for name in flow.effects.reads}
        only_other = {self._hier_root(n) for n in sites.skipped_reads}
        self._record_select_drops(proc, picks, sites.reads, set(), spelled | called | only_other)
        self._record_elements(proc, body, reads - called, spelled)
        return reads

    def _local_reads(
        self,
        assignments: list[TSNode],
        calls: Sequence[tuple[TSNode, _Callee, _CallFlow]],
        inlines: list[_Inline],
        locals_: set[str],
        followed: Collection[str],
    ) -> set[str]:
        """What the variables of a clocked process, and of the tasks written in place, are
        made of: its facts name neither these nor where they go (#767). Not those *followed*."""
        out: set[str] = set()
        own = locals_ - self._own_loops - set(followed)
        frames: list[tuple[list[TSNode], set[str], Mapping[str, str], set[str]]]
        frames = [(assignments, own, {}, set())]
        for inline in inlines:
            inner = self._assignments(inline.body)
            frames.append((inner, set(inline.locals_), inline.rename, set(inline.locals_)))
        for nodes, names, rename, hidden in frames:
            for node in nodes:
                roots = self._only_written([node])[0]
                if names.isdisjoint(map(self._root_name, roots)):
                    continue
                written = {n.id for n in roots}
                read = {self._hier_root(n) for n in self._names(node) if n.id not in written}
                out |= {rename.get(n, n) for n in read - hidden} | self._call_reads(node)
        for _call, _callee, flow in calls:
            if not own.isdisjoint(self._root_name(n) for n in flow.driven):
                out |= flow.data | flow.selects | flow.effects.reads
        return out - locals_ - {""}

    def _followed_variables(
        self, body: TSNode, assignments: list[TSNode], locals_: set[str]
    ) -> dict[str, TSNode | None]:
        """The variables of the clocked process *body* that :meth:`_blocking_walk` follows like
        those of the module (#801), each with the declaration that gives it a value, if any.

        Each mention of one is a value or a target of an assignment, outside of loops, calls
        and indices; all else stays in :meth:`_local_reads`."""
        out: dict[str, TSNode | None] = {}
        decls: list[TSNode] = []
        self._find_all(body, frozenset({"variable_decl_assignment"}), decls)
        for decl in decls:
            name = self._identifier(decl)
            plain = name in locals_ and self._child(decl, "unpacked_dimension") is None
            if plain and name not in self._own_loops and self._in_order(decl, body):
                out[name] = decl if self._child(decl, "expression") is not None else None
        if not out:
            return out
        values = [node for node in out.values() if node is not None]
        inside = {a.id for a in [*assignments, *values]}
        for node in self._names(body):
            name = self._hier_root(node)
            if name in out and not self._in_order(node, body, inside):
                del out[name]
        for name, value in list(out.items()):
            if value is not None and any(self._hier_root(n) in locals_ for n in self._names(value)):
                del out[name]  # ``logic w = v;``
        # Nor what another variable takes that is not followed: an index may be made of it.
        taken = [{self._hier_root(n) for n in self._names(a)} for a in assignments]
        others = locals_ - out.keys()
        while lost := {n for names in taken if names & others for n in names & out.keys()}:
            others |= lost
            for name in lost:
                del out[name]
        return out

    @staticmethod
    def _in_order(node: TSNode, body: TSNode, inside: Collection[int] = ()) -> bool:
        """Whether *node* is in no loop, call, index or ``fork`` of the process *body*, and in
        one of the assignments *inside*, if there are any."""
        found = not inside
        at: TSNode | None = node
        while at is not None and at.id != body.id:
            if at.type in _OUT_OF_ORDER_TYPES:
                return False
            found = found or at.id in inside
            at = at.parent
        return found

    # -- what the variables of a combinational process are made of (#767) ----

    def _names(self, region: TSNode) -> list[TSNode]:
        out: list[TSNode] = []
        self._collect_signal_idents(region, out)
        return out

    def _first_values(self, body: TSNode) -> list[TSNode]:
        """The declarations with a value in *body* (``automatic logic t = a;``)."""
        found: list[TSNode] = []
        self._find_all(body, frozenset({"variable_decl_assignment"}), found)
        return [node for node in found if self._child(node, "expression") is not None]

    def _made_of(
        self,
        body: TSNode,
        assignments: list[TSNode],
        calls: Sequence[tuple[TSNode, _Callee, _CallFlow]],
        locals_: set[str],
        variable: Container[str],
    ) -> dict[str, _Source]:
        """What each variable of the process *body* may hold a value of, through the
        others, too. All that *body* assigns to it anywhere counts, whatever the order."""
        direct: dict[str, _Source] = {}
        values: dict[str, set[str]] = {}  # what each takes other than as an index

        def add(names: Iterable[str], source: _Source, data: Iterable[str]) -> None:
            for name in names:
                direct[name] = _either(direct.get(name, _NOTHING), source)
                values.setdefault(name, set()).update(data)

        own = locals_ - self._own_loops
        if not own:
            return {}
        for node in [*assignments, *self._first_values(body)]:
            roots = self._only_written([node])[0]
            if node.type == "variable_decl_assignment":
                names = {self._local_or_plain(n) for n in self._children(node, *_IDENTIFIER_TYPES)}
            else:
                names = set(map(self._root_name, roots))
            if not (names := names & own):
                continue
            parts: _Parts = {name: {""} for name in self._call_reads(node)}
            written = {n.id for n in roots}
            for ident in self._names(node):
                if ident.id not in written:
                    self._add_part(parts, self._hier_root(ident), ident, variable)
            if node.type == "variable_decl_assignment":
                expr = self._child(node, "expression")
                facts = [("", *self._rhs_facts(expr))] if expr is not None else []
            else:
                facts = self._assign_facts(node, set())
            # The same for each target.
            _lhs, op, data, index = facts[0] if facts else ("", "logic", tuple(parts), ())
            add(names, (op, parts, frozenset(index)), data)
        for _call, _callee, flow in calls:
            taken = flow.data | flow.selects | flow.effects.reads
            add(
                {self._root_name(n) for n in flow.driven} & own,
                ("logic", {name: {""} for name in taken}, frozenset()),
                taken,
            )
        moved: dict[str, str] = {}

        def by(name: str) -> str:
            if name not in moved:
                moved[name] = "logic"  # one that is made of itself
                taken = sorted(values.get(name, ()))
                op = direct.get(name, _NOTHING)[0]
                moved[name] = _chained(op, (by(n) if n in own else "copy" for n in taken))
            return moved[name]

        out: dict[str, _Source] = {}
        for name in direct:
            seen, todo = {name}, [name]
            held: _Parts = {}
            picks: set[str] = set()
            while todo:
                _op, each, selects = direct.get(todo.pop(), _NOTHING)
                picks |= selects
                held = _merged(held, {n: p for n, p in each.items() if n not in locals_})
                more = (each.keys() & locals_) - seen
                seen |= more
                todo += sorted(more)
            out[name] = by(name), held, frozenset(picks)
        # An index that is a variable itself is what that is made of.
        return {
            name: (op, held, frozenset(_through(picks, out).keys() - locals_))
            for name, (op, held, picks) in out.items()
        }

    def _local_or_plain(self, ident: TSNode) -> str:
        name = self._text(ident)
        return self._local_name(ident, name) if name in self._homonyms else name

    def _facts_through(
        self, assignment: TSNode, locals_: set[str], made: Mapping[str, _Source]
    ) -> list[tuple[str, str, tuple[str, ...], tuple[str, ...]]]:
        """:meth:`_assign_facts` of a combinational process, with what the variables of
        the process are *made* of in their place."""
        used = {self._hier_root(n) for n in self._names(assignment)}
        if made.keys().isdisjoint(used):
            return self._assign_facts(assignment, locals_)
        out = []
        for lhs, op, data, index in self._assign_facts(assignment, set()):
            if lhs in locals_ - self._own_loops:
                continue
            sources = _through(data, made)
            picks = _through(index, made).keys() - locals_
            picks |= {n for each in data if each in made for n in made[each][2]}
            op = _chained(op, (made.get(n, _NOTHING)[0] for n in data))
            data = tuple(sorted(sources.keys() - locals_))
            out.append((lhs, op, data, tuple(sorted(picks))))
        return out

    def _loop_sources(self, assignments: Iterable[TSNode]) -> set[str]:
        """What *assignments* give to the :meth:`_loop_variables` of a process: all
        that it does may depend on it, as on a condition."""
        out: set[str] = set()
        for assignment in assignments:
            roots = self._only_written([assignment])[0]
            if self._own_loops.isdisjoint(map(self._root_name, roots)):
                continue
            idents: list[TSNode] = []
            self._collect_signal_idents(assignment, idents)
            out.update(map(self._hier_root, idents))
            out |= self._call_reads(assignment)
        return out

    # -- the parts of nets a process names (#632) ---------------------------

    def _not_constant(self, proc: Node, body: TSNode, locals_: set[str]) -> set[str]:
        """The names that may be no constant of the unit in an index in *body*: its
        locals, own parameters, loop variables, and the genvars around it, unless the
        ``loops`` of *proc* say what they are."""
        shadows: list[TSNode] = []
        self._find_all(
            body, frozenset({"param_assignment", "loop_variables", "loop_variables1"}), shadows
        )
        known = (proc.attrs.get("loops") or proc.attrs.get("index_loops") or {}).get("vars") or ()
        return {
            *locals_,
            *self._loop_genvars(body).difference(known),
            *(word for node in shadows for word in _WORD_RE.findall(self._text(node))),
        }

    def _part_of(self, node: TSNode) -> str:
        """The select behind the net reference *node* (``[0]``, ``[3:0]``, ``.a``);
        ``""`` for the whole net and for what is not understood."""
        at = node
        if at.type in _IDENTIFIER_TYPES:
            if at.parent is not None and at.parent.type == "hierarchical_identifier":
                at = at.parent
        elif at.type != "hierarchical_identifier":
            return ""
        whole = at.parent
        if whole is None or whole.type not in ("primary", "variable_lvalue", "net_lvalue"):
            return ""
        first = [c for c in whole.children if c.type not in _SCOPE_TYPES][0]
        if first.id != at.id or whole.has_error:
            return ""
        call = whole.parent  # ``{s.a, b}``: ``s.a`` is the call of a method for the grammar
        if call is not None and call.type == "method_call" and call.children[0].id == whole.id:
            whole = call if self._child(call, ".") and self._bare_method(call) else whole
        name = self._root_name(at)
        text = "".join(without_comments(self._text(whole)).split())
        text = text.removeprefix("$root.")
        for before in ("", f"{self._unit_name}."):  # ``top.a_q[0]`` in ``top``
            part = text[len(before + name) :]
            if text.startswith(before + name) and part[:1] in ("", "[", "."):
                return part
        return ""

    def _add_part(
        self,
        parts: _Parts,
        name: str,
        node: TSNode | None,
        variable: Container[str] = (),
        inner: bool = False,
    ) -> None:
        """Note in *parts* the part of the net *name* that *node* names, all of it for
        no node and where one of *variable* is in the select. *inner*: the variables of the
        :attr:`_inner_loops` have their names there."""
        part = "" if node is None else self._part_of(node)
        if inner and part and node is not None:
            part = self._by_loop(part, node)
        if any(word in variable for word in _WORD_RE.findall(part)):
            part = ""
        parts.setdefault(name, set()).add(part)

    def _by_loop(self, part: str, node: TSNode) -> str:
        """*part* of a net at *node* with the variables of the loops around it as
        :attr:`_inner_loops` names them."""
        around = [loop for loop in self._inner_loops if loop.start <= node.start_byte < loop.end]
        names: dict[str, str] = {}
        for loop in around:  # the innermost is the last
            names.update({name: key for name, (key, _spec) in loop.vars.items()})
        return _WORD_RE.sub(lambda m: names.get(m[0], m[0]), part) if names else part

    def _find_inner_loops(self, body: TSNode, locals_: set[str]) -> list[InnerLoop]:
        """The ``for`` and ``foreach`` loops of the process *body* whose variables have
        known values in it (#797), by their start: nothing but the head of the loop writes
        them, and the bounds are no variables. *locals_* are the names that *body* declares."""
        found: list[TSNode] = []
        self._find_all(body, frozenset({"loop_statement"}), found)
        out: list[InnerLoop] = []
        hidden = {*locals_, *self._own_loops, *self._loop_genvars(body)}
        for loop in sorted(found, key=lambda each: (each.start_byte, -each.end_byte)):
            inside = loop.children[-1]
            vars_: dict[str, tuple[str, list[str]]] = {}
            if (names := self._child(loop, "loop_variables")) is not None:
                array = self._child(loop, *_IDENTIFIER_TYPES, "hierarchical_identifier")
                net = self._hier_root(array) if array is not None else ""
                texts = [self._text(n).strip() for n in names.children]
                plain = len(texts) % 2 == 1 and set(texts[1::2]) <= {","}
                for n, name in enumerate(texts[::2] if plain and "," not in texts[::2] else ()):
                    if net and net not in hidden and array is not None:
                        vars_[name] = "", ["in", net, str(n)]
            elif (read := stepped(self._text_before(inside, loop))) is not None:
                name, spec = read
                if hidden.isdisjoint(_WORD_RE.findall(" ".join((spec[0], spec[2], spec[4])))):
                    vars_[name] = "", spec
            begins = self._child(loop, "for_initialization")
            steps = self._child(loop, "for_step")
            heads = [at for at in (begins, steps, names) if at is not None]
            vars_ = {
                name: (f"{name}__for{len(out)}", spec)
                for name, (_key, spec) in vars_.items()
                if name in hidden
                and name not in self._homonyms
                and all(self._inside(node, heads) for node in self._writes_to(loop, name))
            }
            # One that is not known hides that of a loop around it.
            other = {self._text(n).strip() for n in names.children} if names is not None else set()
            if begins is not None:
                other |= set(_WORD_RE.findall(self._text(begins))) & hidden
            for name in other - vars_.keys():
                vars_[name] = name, []
            out.append(InnerLoop(inside.start_byte, loop.end_byte, vars_))
        return out

    def _part_entries(
        self,
        assignment: TSNode,
        locals_: set[str],
        variable: Container[str],
        made: Mapping[str, _Source],
    ) -> list[list[Any]]:
        """``[name, [selects], {name: [selects]}]`` of each net that *assignment*
        writes: the parts it writes, and those of the nets it reads."""
        roots: list[TSNode] = []
        lvalue = self._child(assignment, "variable_lvalue", "net_lvalue")
        if lvalue is not None:
            self._lvalue_roots(lvalue, roots)
        to: _Parts = {}
        for node in roots:
            name = self._root_name(node)
            self._add_part(to, name, node, variable, True)
        inner: list[TSNode] = []
        self._collect_signal_idents(assignment, inner)
        sources: _Parts = {}
        for node in inner:
            if node.id not in {n.id for n in roots}:
                self._add_part(sources, self._hier_root(node), node, variable, True)
        for name in sources.keys() & made.keys():
            sources = _merged(sources, made[name][1])
        return [
            [
                name,
                sorted(to.get(name, {""})),
                {n: sorted(sources.get(n, {""})) for n in sorted({*data, *index})},
            ]
            for name, _op, data, index in self._facts_through(assignment, locals_, made)
        ]

    def _edge_parts(self, proc: Node, site: TSNode, entries: Iterable[dict[str, object]]) -> None:
        """Record in ``attrs["parts"]["e"]`` the parts of nets of the edge terms
        *entries*, for the nets whose parts read (``r``) are all known."""
        parts = proc.attrs.get("parts") or {}
        known = (proc.attrs.get("loops") or {}).get("vars") or ()
        variable = self._loop_genvars(site).difference(known)
        found: _Parts = {}
        for entry in entries:
            name = str(entry["name"])
            if entry["edge"] and name in parts.get("r", {}):
                text = "".join(without_comments(str(entry["term"])).split())
                part = text[len(name) :] if text.startswith(name) else ""
                if not variable.isdisjoint(_WORD_RE.findall(part)):
                    part = ""
                found.setdefault(name, set()).add(part)
        if found:
            parts["e"] = {name: sorted(texts) for name, texts in sorted(found.items())}

    def _record_elements(
        self, proc: Node, region: TSNode, reads: set[str], locals_: set[str]
    ) -> None:
        """Record ``attrs["elements"]`` (:meth:`_element_reads`), if any."""
        if elements := self._element_reads(region, reads, locals_):
            proc.attrs["elements"] = elements

    def _element_reads(
        self, region: TSNode, reads: set[str], locals_: set[str]
    ) -> dict[str, list[str]]:
        """``{name: [index texts]}`` (#548), the one element *region* reads of
        each net *reads* names, where that is all it says of the net: every
        mention of the name in *region* is a read of that same constant-looking
        element (``q[1]``, ``q[K]``, ``q[1][2]``).

        A name left out is read whole, for all the graph knows: a slice, two
        elements, a method (``q.or()``), a member, an event control, an index
        naming a local or a generate loop's variable. Whether a name in an
        index is a constant is for the linked design to say
        (:mod:`hdl_kgraph.graph.elements`).
        """
        selected = reads.intersection(_SELECTED_RE.findall(self._text(region)))
        if not selected:
            return {}
        mentions: list[TSNode] = []
        self._find_all(region, frozenset(_IDENTIFIER_TYPES), mentions)
        variable = locals_ | self._loop_genvars(region)
        found: dict[str, set[tuple[str, ...]]] = {}
        whole: set[str] = set()
        for mention in mentions:
            holder = mention.parent
            name = self._in_package(
                mention if holder is None or holder.type != "hierarchical_identifier" else holder,
                self._text(mention),
            )
            if name not in selected or name in whole:
                continue
            element = self._constant_element(mention, variable)
            if element is None:
                whole.add(name)
            else:
                found.setdefault(name, set()).add(element)
        return {
            name: list(next(iter(indices)))
            for name, indices in sorted(found.items())
            if name not in whole and len(indices) == 1
        }

    def _constant_element(self, mention: TSNode, variable: set[str]) -> tuple[str, ...] | None:
        """The index texts when the identifier *mention* is the whole base of a
        plain element select, no index naming one of *variable*; else None."""
        base = mention.parent
        if base is None or base.type != "hierarchical_identifier" or base.child_count != 1:
            return None
        primary = base.parent
        if primary is None or primary.type != "primary":
            return None
        select = primary.children[-1]
        if [c.id for c in primary.children if c.type not in _SCOPE_TYPES] != [base.id, select.id]:
            return None
        if select.type != "select" or any(c.type != "bit_select" for c in select.children):
            return None
        indices: list[str] = []
        for child in (part for bits in select.children for part in bits.children):
            if child.type in ("[", "]"):
                continue
            text = "".join(self._text(child).split())
            if child.type != "expression" or not _CONSTANT_INDEX_RE.fullmatch(text):
                return None
            if not variable.isdisjoint(_WORD_RE.findall(text)):
                return None
            indices.append(text)
        return tuple(indices) or None

    @staticmethod
    def _inside(node: TSNode, regions: list[TSNode]) -> bool:
        spans = [(r.start_byte, r.end_byte) for r in regions]
        return any(lo <= node.start_byte and node.end_byte <= hi for lo, hi in spans)

    def _lvalue_nodes(self, actual: TSNode) -> list[TSNode]:
        out: list[TSNode] = []
        self._expr_lvalue_roots(actual, out)
        return out

    def _blocking_walk(
        self,
        node: TSNode,
        state: _BlockingState,
        locals_: set[str],
        facts: set[tuple[str, str, tuple[str, ...], tuple[str, ...]]],
    ) -> _BlockingState:
        """The transfer facts of a clocked process in statement order (#261).

        A read of a net after a blocking assignment to it in the same process
        sees that assignment's value, not the register: ``m1 = a; m2 <= m1;``
        loads ``m2`` from ``a``, so its fact is ``m2 copy [a]``, one stage, not
        two. A read before it (``m2 = m1; m1 = a;``) sees the register. Where
        the order is not certain — the assignment is in only some branches of
        an ``if``/``case``, partial (``m[0] = a``, ``m += a``), or in a loop —
        the read is taken as both, so the stage is not counted on that path:
        over-reporting a crossing is the safe error. Returns the state after
        *node*; *state* may be modified.
        """
        kind = node.type
        if kind in _ASSIGNMENT_TYPES and self._is_assignment(node):
            state = self._blocking_assign(node, state, locals_, facts)
            if kind == "inc_or_dec_expression" or _STEP_RE.search(self._text(node)) is None:
                return state
            return self._blocking_children(node, state, locals_, facts)  # ``q <= s++``
        if kind == "variable_decl_assignment" and self._followed:
            name = self._identifier(node)
            value = self._child(node, "expression")
            if value is not None and name in self._followed:
                made = self._rhs_facts(value)
                self._followed_made.add((name, *made))
                around = node.parent.parent if node.parent is not None else None
                lifetime = self._child(around, "lifetime") if around is not None else None
                if lifetime is not None and self._text(lifetime).strip() == "automatic":
                    state[name] = (frozenset({made}), False)
            return state
        if kind in ("tf_call", "method_call_body") and node.id in self._inlines:
            # #272: the task's body, in place of the call
            outs = [
                self._walk_inlined(inline, dict(state), locals_, facts)
                for inline in self._inlines[node.id]
            ]
            return outs[0] if len(outs) == 1 else _merge_blocking(outs)
        if kind in _ALTERNATIVE_TYPES:
            if kind == "conditional_statement":
                branches = self._children(node, "statement_or_null")
                total = len(branches) > len(self._children(node, "cond_predicate"))
            elif kind == "par_block":
                branches = self._children(node, "statement_or_null", "statement")
                total = False
            else:
                branches = [c for c in node.children if c.type in _CASE_ITEM_TYPES]
                total = kind == "case_statement" and any(
                    self._child(item, "default") is not None for item in branches
                )
            outs = [self._blocking_walk(b, dict(state), locals_, facts) for b in branches]
            if not total:
                outs.append(state)  # no branch taken
            return _merge_blocking(outs)
        if kind == "loop_statement":
            # A later iteration reads what an earlier one assigned.
            first = self._blocking_children(node, dict(state), locals_, facts)
            again = self._blocking_children(node, _merge_blocking([state, first]), locals_, facts)
            return _merge_blocking([state, again])
        return self._blocking_children(node, state, locals_, facts)

    def _walk_inlined(
        self,
        inline: _Inline | None,
        state: _BlockingState,
        locals_: set[str],
        facts: set[tuple[str, str, tuple[str, ...], tuple[str, ...]]],
    ) -> _BlockingState:
        """:meth:`_blocking_walk` of an inlined task's body."""
        if inline is None:
            return state
        self._inline_frame = inline
        try:
            for child in self._children(inline.body, "statement_or_null"):
                state = self._blocking_walk(child, state, locals_, facts)
        finally:
            self._inline_frame = None
        return state

    def _blocking_children(
        self,
        node: TSNode,
        state: _BlockingState,
        locals_: set[str],
        facts: set[tuple[str, str, tuple[str, ...], tuple[str, ...]]],
    ) -> _BlockingState:
        for child in node.children:
            state = self._blocking_walk(child, state, locals_, facts)
        return state

    def _blocking_assign(
        self,
        assignment: TSNode,
        state: _BlockingState,
        locals_: set[str],
        facts: set[tuple[str, str, tuple[str, ...], tuple[str, ...]]],
    ) -> _BlockingState:
        """One assignment's facts with the blocking values that reach it
        substituted; a blocking one then sets its targets in *state*."""
        frame = self._inline_frame
        if frame is None:
            raw = self._assign_facts(assignment, locals_)
        else:  # an inlined task's assignment, in the caller's nets (#272)
            raw = []
            for lhs, op, data, index in self._assign_facts(assignment, set(frame.locals_)):
                lhs = frame.rename.get(lhs, lhs)
                if lhs in locals_:
                    continue
                data = tuple(sorted({frame.rename.get(n, n) for n in data} - locals_))
                index = tuple(sorted({frame.rename.get(n, n) for n in index} - locals_))
                raw.append((lhs, op, data, index))
        resolved = [
            (lhs, *_resolve_blocking(op, data, index, state)) for lhs, op, data, index in raw
        ]
        facts.update(resolved)
        if assignment.type not in _BLOCKING_TYPES or not resolved:
            return state
        if frame is not None:
            self._inline_blocking.update(lhs for lhs, *_rest in resolved)
        lvalue = self._child(assignment, "variable_lvalue", "net_lvalue")
        op_node = self._child(assignment, "assignment_operator")
        plain = assignment.type != "inc_or_dec_expression" and (
            op_node is None or self._text(op_node).strip() == "="
        )
        whole = self._whole_targets(lvalue) if lvalue is not None and plain else set()
        if frame is not None:
            whole = {frame.rename.get(n, n) for n in whole}
        for lhs, op, data, index in resolved:
            value = (op, data, index)
            if lhs in whole:
                state[lhs] = (frozenset({value}), False)
            else:  # a part (``m[0] = a``, ``m += a``): the rest is the old value
                defs, old = state.get(lhs, (frozenset(), True))
                state[lhs] = (defs | {value}, old)
        return state

    def _shifted(self, assignment: TSNode) -> str | None:
        """The name one part of which *assignment* loads from another part
        (``s[1] <= s[0]``, #606)."""
        lvalue = self._child(assignment, "variable_lvalue")
        value = self._child(assignment, "expression")
        if lvalue is None or value is None:
            return None
        to, source = (
            _PART_RE.fullmatch("".join(self._text(node).split())) for node in (lvalue, value)
        )
        if to is None or source is None or to[1] != source[1] or to[2] == source[2]:
            return None
        return to[1]

    def _whole_targets(self, lvalue: TSNode) -> set[str]:
        """Names an lvalue assigns whole: a bare identifier, alone or in a
        concatenation (``{p, q}``), with no select or member."""
        nested = self._children(lvalue, "net_lvalue", "variable_lvalue")
        if nested:
            out: set[str] = set()
            for inner in nested:
                out |= self._whole_targets(inner)
            return out
        kids = lvalue.children
        if len(kids) != 1 or kids[0].type != "hierarchical_identifier":
            return set()
        names = kids[0].children
        if len(names) != 1 or names[0].type not in _IDENTIFIER_TYPES:
            return set()
        return {self._text(names[0])}

    def _assign_facts(
        self, assignment: TSNode, locals_: set[str]
    ) -> list[tuple[str, str, tuple[str, ...], tuple[str, ...]]]:
        """``(lhs root, op, data roots, index roots)`` for one assignment (#190).

        ``op`` is ``copy`` when the RHS only moves bits (identifiers,
        concatenations, literals), ``gray`` for the binary-to-gray idiom
        ``b ^ (b >> 1)``, else ``logic``. Identifiers inside a select (on either
        side) are *index* roots: a non-constant index is a mux, not a copy.
        The variable of a generate loop is none (:meth:`_fixed_genvars`).
        """
        lvalue = self._child(assignment, "variable_lvalue", "net_lvalue")
        if lvalue is None:
            return []
        roots: list[TSNode] = []
        self._lvalue_roots(lvalue, roots)
        root_ids = {n.id for n in roots}
        # A reader elsewhere may see a loop variable of the module (#750).
        lhs_names = sorted({self._root_name(n) for n in roots} - (locals_ - self._own_loops))
        if not lhs_names:
            return []
        index: set[str] = set()
        lhs_idents: list[TSNode] = []
        self._collect_signal_idents(lvalue, lhs_idents)
        index.update(self._hier_root(n) for n in lhs_idents if n.id not in root_ids)
        expr = None
        for child in assignment.children:
            if child.type == "expression":
                expr = child
        if expr is None:
            held = assignment.type == "inc_or_dec_expression"  # ``s++`` loads what ``s`` holds
            idx = tuple(sorted(index - locals_))
            return [
                (lhs, "logic", (lhs,) if held and lhs not in locals_ else (), idx)
                for lhs in lhs_names
            ]
        op, data_t, index_t = self._rhs_facts(expr)
        op_node = self._child(assignment, "assignment_operator")
        if op_node is not None and self._text(op_node).strip() != "=":
            op = "logic"  # ``x += y`` reads and combines
        streams: list[TSNode] = []
        self._find_all(lvalue, frozenset({"streaming_concatenation"}), streams)
        if streams:
            op = "logic"  # as on the right-hand side: the bits change places
        if data_t and assignment.parent is not None and assignment.parent.type == _FORCE_TYPE:
            op = "logic"  # it follows its value until the release: no stage of flops
        data = set(data_t) - locals_
        index |= set(index_t)
        stands: dict[str, str] = {}
        if names := index & locals_:
            fixed = self._fixed_index(assignment, names, locals_)
            if fixed is None:
                op = "logic" if op in _MOVES else op  # a multiplexer (#767)
            elif self._loop_genvars(assignment):
                stands = self._stands_for(assignment, names)
            index |= fixed or set()
        index -= locals_
        self._note_loop_parts(assignment, lvalue, expr, data_t, stands, locals_)
        index -= self._fixed_genvars(assignment, lvalue, expr, data_t, stands)
        index.discard("")
        return [(lhs, op, tuple(sorted(data)), tuple(sorted(index))) for lhs in lhs_names]

    # -- the variables of a process in an index (#767) -----------------------

    def _fixed_index(
        self, assignment: TSNode, names: set[str], locals_: set[str]
    ) -> set[str] | None:
        """Whether each of *names*, variables of the process in an index of
        *assignment*, is the iteration of a loop or a constant there: the names it is
        made of that pass 2 may know as a constant. ``None`` when that is not proven:
        then the index is a run-time one."""
        idents: list[TSNode] = []
        self._collect_signal_idents(assignment, idents)
        roots = {n.id for n in self._only_written([assignment])[0]}
        out: set[str] = set()
        for node in idents:
            if node.id not in roots and (name := self._hier_root(node)) in names:
                found = self._fixed_at(node, name, locals_)
                if found is None:
                    return None
                out |= found
        return out

    def _fixed_at(self, mention: TSNode, name: str, locals_: set[str]) -> set[str] | None:
        """:meth:`_fixed_index` of the variable *name* of the process at *mention*: what
        gives it its value there is the head of a loop around it, or a plain assignment
        in front of it, in the same block or one around it."""
        out: set[str] = set()
        maybe: list[Branches] = []
        inner = mention
        while (outer := inner.parent) is not None:
            if outer.type in _UNIT_DECL_TYPES or outer.type == "par_block":
                return None
            if outer.type == "loop_statement":
                start = self._child(outer, "for_initialization")
                if start is not None and start.id != inner.id:
                    head = self._loop_head(outer, name, locals_)
                    if head is not None:
                        return out | head
                if self._writes_to(outer, name):
                    return None  # of an earlier iteration
            if outer.type in _SEQUENCE_TYPES:
                before = [c for c in outer.children if c.end_byte <= inner.start_byte]
                for statement in reversed(before):
                    if not self._writes_to(statement, name):
                        continue
                    value = self._plain_value(statement, name, outer)
                    found = None if value is None else self._fixed_names(value, locals_)
                    if found is None:
                        return None
                    out |= found
                    here, there = self._branches(mention), self._branches(statement)
                    maybe.append(tuple(test for test in there if test not in here))
                    if covers_every_compile(maybe):
                        return out
            inner = outer
        return None

    def _stands_for(self, site: TSNode, names: Iterable[str]) -> dict[str, str]:
        """The text of the value that each of *names*, variables of the process that
        :meth:`_fixed_index` knows, has at *site*, as far as one assignment gives it and
        it has room for each value of a genvar."""
        out: dict[str, str] = {}
        for name in names:
            if not self._holds_genvar(site, name):
                continue
            inner = site
            while (outer := inner.parent) is not None and outer.type not in _UNIT_DECL_TYPES:
                before = [c for c in outer.children if c.end_byte <= inner.start_byte]
                writes = [c for c in before if self._writes_to(c, name)]
                if outer.type in _SEQUENCE_TYPES and writes:
                    value = self._plain_value(writes[-1], name, outer)
                    if value is not None and self._branches(writes[-1]) == self._branches(site):
                        used = {self._hier_root(n) for n in self._names(value)} - {name}
                        text = "".join(self._text(value).split())
                        text = _with_values(text, self._stands_for(writes[-1], used))
                        cast = _CAST_NAME_RE.fullmatch(text)
                        out[name.partition("#")[0]] = cast[1] if cast else text
                    break
                if outer.type == "loop_statement" and self._writes_to(outer, name):
                    break
                inner = outer
        return out

    def _holds_genvar(self, site: TSNode, name: str) -> bool:
        """Whether the declaration of the variable *name* seen at *site* is of an
        ``int``: a shorter one may be the same in two iterations of a generate loop."""
        around = site.parent
        while around is not None and around.type not in _UNIT_DECL_TYPES:
            for child in around.children if around.type in _SEQUENCE_TYPES else ():
                decls: list[TSNode] = []
                self._find_all(child, frozenset({"data_declaration"}), decls)
                for decl in decls:
                    held: list[TSNode] = []
                    self._find_all(decl, frozenset({"variable_decl_assignment"}), held)
                    if any(
                        name in map(self._local_or_plain, self._children(n, *_IDENTIFIER_TYPES))
                        for n in held
                    ):
                        return _INDEX_DECL_RE.match(self._text(decl).lstrip()) is not None
            around = around.parent
        return False

    def _loop_head(self, loop: TSNode, name: str, locals_: set[str]) -> set[str] | None:
        """The names that the variable *name* of the ``for`` statement *loop* is made of,
        ``None`` unless only the head of the loop writes it, from constants."""
        start, steps = self._child(loop, "for_initialization"), self._child(loop, "for_step")
        if start is None or steps is None:
            return None
        out: set[str] = set()
        begun = False
        for node in self._writes_to(loop, name):
            in_start = self._inside(node, [start])
            if not in_start and not self._inside(node, [steps]):
                return None
            begun = begun or in_start
            if node.type == "inc_or_dec_expression":
                continue
            value = self._child(node, "expression")
            own = "" if in_start else name
            found = None if value is None else self._fixed_names(value, locals_, own)
            if found is None:
                return None
            out |= found
        return out - self._loop_genvars(loop) if begun else None

    def _writes_to(self, region: TSNode, name: str) -> list[TSNode]:
        """The assignments and declarations in *region* that write or hide the variable
        *name* of the process, and the arguments of the calls that may."""
        found: list[TSNode] = []
        self._find_all(region, _ASSIGNMENT_TYPES, found)
        out = [
            node
            for node in found
            if any(self._root_name(n) == name for n in self._only_written([node])[0])
        ]
        found = []
        self._find_all(
            region, frozenset({"variable_decl_assignment", "for_variable_declaration"}), found
        )
        out += [
            n
            for n in found
            if name in map(self._local_or_plain, self._children(n, *_IDENTIFIER_TYPES))
        ]
        found = []
        self._find_all(region, frozenset({"list_of_arguments"}), found)
        for node in found:
            roots = [n for each in self._children(node, "expression") for n in self._outputs(each)]
            if name in map(self._root_name, roots) and not self._is_pure(node.parent):
                out.append(node)
        return out

    def _outputs(self, actual: TSNode) -> list[TSNode]:
        out: list[TSNode] = []
        self._expr_lvalue_roots(actual, out)
        return out

    def _is_pure(self, call: TSNode | None) -> bool:
        """Whether *call* is of a system function that only its arguments matter to."""
        name = None if call is None else self._child(call, "system_tf_identifier")
        return name is not None and self._text(name) in _PURE_FUNCTIONS

    def _plain_value(self, statement: TSNode, name: str, block: TSNode) -> TSNode | None:
        """What *statement* of *block* gives the variable *name*, if that is all it does:
        ``name = value;``, or its declaration with a value."""
        writes = self._writes_to(statement, name)
        if len(writes) != 1:
            return None
        node = writes[0]
        value = self._child(node, "expression")
        if node.type == "variable_decl_assignment":
            # Without ``automatic`` it gets the value once, before all else.
            each_time = self._text(statement).split(maxsplit=1)[0] == "automatic"
            return value if each_time or len(self._writes_to(block, name)) == 1 else None
        lvalue, op = self._target(node), self._child(node, "assignment_operator")
        if node.type != "operator_assignment" or lvalue is None or op is None:
            return None
        at = node
        while at.id != statement.id and at.parent is not None:
            at = at.parent
            if at.type not in _STATEMENT_TYPES and at.type != "blocking_assignment":
                return None  # in a condition or a loop
        plain = self._text(op).strip() == "=" and name.partition("#")[0] in self._whole_targets(
            lvalue
        )
        return value if plain else None

    def _fixed_names(self, value: TSNode, locals_: set[str], own: str = "") -> set[str] | None:
        """The names in the expression *value* that pass 2 may know as a constant, where
        all others are constants or iterations: ``None`` for a signal, or for a call
        that may give another value each time. *own* is left out."""
        doubt: list[TSNode] = []
        self._find_all(value, _ASSIGNMENT_TYPES | {"tf_call", "system_tf_call"}, doubt)
        if value.has_error or not all(map(self._is_pure, doubt)):
            return None
        idents: list[TSNode] = []
        self._collect_signal_idents(value, idents)
        out: set[str] = set()
        for node in idents:
            name = self._hier_root(node)
            if name in locals_:
                found = set() if name == own else self._fixed_at(node, name, locals_)
                if found is None:
                    return None
                out |= found
            elif name in self._unit_constants:
                continue
            elif name in self._loop_genvars(node):
                out.add(name)
            elif not name or name in self._unit_names or is_hier_name(name):
                return None
            else:
                out.add(name)
        return out

    def _rhs_facts(self, expr: TSNode) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
        """``(op, data roots, index roots)`` of a right-hand side (#190)."""
        data: set[str] = set()
        index: set[str] = set()
        op = "copy"
        if self._gray_source(expr) is not None:
            op = "gray"
        if not self._copy_rhs(expr, data, index):
            op = "logic" if op == "copy" else op
            idents: list[TSNode] = []
            self._collect_signal_idents(expr, idents)
            data.update(self._hier_root(n) for n in idents)
            data -= index
            if op == "logic":
                kind = self._inversion(expr)
                op = kind if kind in ("invert", "not") else op
        data |= self._call_reads(expr)  # a called function's own reads (#239)
        data.discard("")
        index.discard("")
        return op, tuple(sorted(data)), tuple(sorted(index))

    def _copy_rhs(self, node: TSNode, data: set[str], index: set[str]) -> bool:
        """Collect *node*'s roots; True when it is a plain bit copy (#190)."""
        if node.type == "hierarchical_identifier":
            named: list[TSNode] = []
            self._collect_signal_idents(node, named)
            data.add(self._hier_root(node))
            index.update(self._hier_root(n) for n in named[1:])  # ``s[i].a``
            return True
        if node.type == "select":
            idents: list[TSNode] = []
            self._collect_signal_idents(node, idents)
            index.update(self._hier_root(n) for n in idents)
            return True
        if node.type == "primary_literal":
            return True
        if node.type in _SCOPE_TYPES:
            return True
        item = self._sole_call(node)
        if self._bare_method(item) and self._hier_root(item):
            data.add(self._hier_root(item))
            return True
        held = self._member_object(node)
        if held is not None:
            return self._copy_rhs(held, data, index)
        if node.type not in _COPY_RHS_TYPES:
            return False
        ok = True
        for child in node.children:
            if child.type == "constant_expression":  # how often ``{2{x}}`` repeats it
                continue
            ok = self._copy_rhs(child, data, index) and ok
        return ok

    def _inversion(self, node: TSNode) -> str | None:
        """How *node* only moves bits (#606), one of :data:`_MOVES`: ``copy``,
        ``invert`` with a ``~``, which keeps the bits apart, ``not`` with a
        ``!``, which does so only on a single bit (the linked design knows).
        ``None`` for anything else."""
        if node.type in ("hierarchical_identifier", "select", "primary_literal"):
            return "copy"
        if node.type in ("unary_operator", "ERROR"):  # ``~~a`` is an error of the grammar
            text = "".join(self._text(node).split())
            if not text or not set(text) <= {"~", "!"}:
                return None
            return "not" if "!" in text else "invert"
        if node.type in _SCOPE_TYPES:
            return "copy"
        held = self._member_object(node)
        if held is not None:
            return self._inversion(held)
        item = self._sole_call(node)
        if self._package_item(item) and self._bare_method(item):
            return "copy"
        if node.type not in _COPY_RHS_TYPES:
            return None
        worst = "copy"
        for child in node.children:
            if child.type == "constant_expression":  # how often ``{2{x}}`` repeats it
                continue
            kind = self._inversion(child)
            if kind is None:
                return None
            worst = max(worst, kind, key=_MOVES.index)
        return worst

    def _gray_source(self, expr: TSNode) -> str | None:
        """``b`` when *expr* is ``b ^ (b >> 1)``, ``b ^ {1'b0, b[7:1]}`` (either operand
        order) or ``{b[7], b[7:1] ^ b[6:0]}`` (#800), else None."""
        expr = self._strip_parens(expr)
        if (pieces := self._two_pieces(expr)) is not None:
            return self._gray_pieces(*pieces)
        kids = expr.children
        if len(kids) != 3 or kids[1].type != "^":
            return None
        for plain, shifted in ((kids[0], kids[2]), (kids[2], kids[0])):
            name = self._bare_name(plain)
            inner = self._strip_parens(shifted)
            parts = inner.children
            if (
                name
                and len(parts) == 3
                and parts[1].type == ">>"
                and self._bare_name(parts[0]) == name
                and self._text(parts[2]).strip() in ("1", "1'b1", "1'd1")
            ):
                return name
            if name and (pieces := self._two_pieces(inner)) is not None:
                zero, rest = ("".join(self._text(piece).split()) for piece in pieces)
                found = _PART_RE.fullmatch(rest) if _ZERO_BIT_RE.fullmatch(zero) else None
                if found is not None and found[1] == name:
                    left, op, right = range_bounds(found[2])
                    if (op, right) == (":", "1") and self._is_top_bit(name, left):
                        return name
        return None

    def _two_pieces(self, node: TSNode) -> list[TSNode] | None:
        """The two parts of the concatenation *node*."""
        while node.type == "primary" and node.child_count == 1:
            node = node.children[0]
        pieces = self._children(node, "expression") if node.type == "concatenation" else []
        return [self._strip_parens(p) for p in pieces] if len(pieces) == 2 else None

    def _gray_pieces(self, top: TSNode, rest: TSNode) -> str | None:
        """``b`` of ``{b[7], b[7:1] ^ b[6:0]}``: the gray code of these bits of it."""
        kids = rest.children
        if len(kids) != 3 or kids[1].type != "^":
            return None
        texts = ("".join(self._text(node).split()) for node in (top, kids[0], kids[2]))
        found = [_PART_RE.fullmatch(text) for text in texts]
        if any(part is None for part in found):
            return None
        (name, high), one, other = ((part[1], range_bounds(part[2])) for part in found if part)
        ranges = {one[1][2]: one[1], other[1][2]: other[1]}
        if one[0] != name or other[0] != name or high[1] or ranges.keys() != {"0", "1"}:
            return None
        below = (high[0], ":", "1"), (_one_less(high[0]), ":", "0")
        return name if (ranges["1"], ranges["0"]) == below else None

    def _is_top_bit(self, name: str, index: str) -> bool:
        """Whether *index* is the leftmost bit of the vector *name* of this unit, which ends
        at bit 0."""
        prefix = f"{self._unit_name}."
        types = {
            "".join(f"{node.attrs.get(key) or ''}" for key in ("type_text", "unpacked_dims"))
            for node in self.ir.nodes
            if node.name == name
            and node.kind in (NodeKind.PORT, NodeKind.SIGNAL)
            and f"{node.qualified_name}.".startswith(prefix)
        }
        return (
            len(types) == 1
            and re.fullmatch(
                rf"(?:reg|logic|wire|bit|var|unsigned|signed)*\[{re.escape(index)}:0\]",
                "".join(types.pop().split()),
            )
            is not None
        )

    def _strip_parens(self, node: TSNode) -> TSNode:
        while True:
            if node.type in ("expression", "mintypmax_expression") and node.named_child_count == 1:
                node = node.named_children[0]
            elif node.type == "primary" and node.child_count == 3 and node.children[0].type == "(":
                node = node.children[1]
            else:
                return node

    def _bare_name(self, node: TSNode) -> str:
        node = self._strip_parens(node)
        if node.type == "primary":
            named = [c for c in node.children if c.type not in _SCOPE_TYPES]
            node = named[0] if len(named) == 1 else node
        if node.type == "hierarchical_identifier":
            root = self._hier_root(node)
            whole = without_comments(self._text(node)).strip().removeprefix("$root.")
            if (
                node.child_count == 1
                or is_hier_name(root)
                or "".join(whole.split()) == f"{self._unit_name}.{root}"  # ``top.a`` in ``top``
            ):
                return root
        node = self._sole_call(node)
        if self._child(node, "::") is not None:
            return self._package_item(node)
        return self._called_path(node) if node.type == "method_call" else ""

    def _shared_scope(self, node: TSNode) -> str | None:
        """Of which scope the net or variable the declaration *node* makes is, if it
        is one of the whole design (#573): a ``package``, or the compilation
        ``unit`` (``$unit``)."""
        if self.scope.kind is NodeKind.PACKAGE:
            return "package"
        return "unit" if len(self.scopes) == 1 else None

    def _on_shared_declaration(self, node: TSNode, shared: str) -> None:
        """The SIGNALs of the declaration *node* of a package or of ``$unit``. An
        initial value makes no process: nothing drives them so again. A ``const`` is
        no net."""
        self._count_subtree_errors(node)
        if self._child(node, "const") is not None:
            return
        lists = self._children(
            node, "list_of_net_decl_assignments", "list_of_variable_decl_assignments"
        )
        decls = [
            decl
            for each in lists
            for decl in self._children(each, "net_decl_assignment", "variable_decl_assignment")
        ]
        for decl in decls:
            if name := self._identifier(decl):
                self._declare_signal(
                    node,
                    decl,
                    name,
                    self._child(node, "data_type_or_implicit"),
                    self._child(node, "net_type"),
                    is_net=node.type == "net_declaration",
                    shared=shared,
                )

    def _on_net_declaration(self, node: TSNode) -> None:
        if not self._in_dataflow_scope():
            if shared := self._shared_scope(node):
                self._on_shared_declaration(node, shared)
            return
        self._count_subtree_errors(node)
        net_type_node = self._child(node, "net_type")
        type_node = self._child(node, "data_type_or_implicit")
        decl_list = self._child(node, "list_of_net_decl_assignments")
        if decl_list is None:
            return
        for decl in self._children(decl_list, "net_decl_assignment"):
            name = self._identifier(decl)
            if not name:
                continue
            self._declare_signal(node, decl, name, type_node, net_type_node, is_net=True)
            self._decl_init_dataflow(decl, name)

    def _on_data_declaration(self, node: TSNode) -> None:
        decl_list = self._child(node, "list_of_variable_decl_assignments")
        if decl_list is None:
            # A nested type_declaration / package import / net-type alias:
            # let the normal dispatch see it.
            self._visit_children(node)
            return
        if not self._in_dataflow_scope():
            if shared := self._shared_scope(node):
                self._on_shared_declaration(node, shared)
            return  # class properties and subroutine locals are not SIGNALs
        self._count_subtree_errors(node)
        type_node = self._child(node, "data_type_or_implicit")
        for decl in self._children(decl_list, "variable_decl_assignment"):
            name = self._identifier(decl)
            if not name:
                continue
            self._declare_signal(node, decl, name, type_node, None, is_net=False)
            self._decl_init_dataflow(decl, name)

    def _declare_signal(
        self,
        node: TSNode,
        decl: TSNode,
        name: str,
        type_node: TSNode | None,
        net_type_node: TSNode | None,
        *,
        is_net: bool,
        shared: str | None = None,
    ) -> None:
        """The SIGNAL *decl* (one name of the declaration *node*) declares, or
        the PORT of this unit it redeclares (``output q; reg q;``, #450)."""
        net_type = self._text(net_type_node) if net_type_node is not None else ""
        type_text = self._text(type_node) if type_node is not None else ""
        unpacked = "".join(self._text(d) for d in self._children(decl, *_UNPACKED_DIMS))
        attributes = self._attribute_instances(node)
        declared_net: bool | None = is_net
        if is_net and type_node is None and net_type_node is None:
            # `my_t q;` / `bus_if b;`: the grammar reads a bare type name as
            # a net declaration's leading identifier (#450, #514).
            type_text, declared_net = self._identifier(node), None
        declared = _PortDecl(
            origin="body",
            conditional=self._origin(decl).ambiguous,
            type_text=type_text,
            net_type=net_type,
            unpacked_dims=unpacked,
            is_net=declared_net,
            attributes=attributes,
        )
        in_body = self._in_unit_body(node)
        port = self.scope.ports.get(name) if in_body else None
        if port is not None and self._redeclares(port, declared):
            self.scope.port_decls.setdefault(name, []).append(declared)
            self._type_port(name)
            return
        signal = self._new_node(
            NodeKind.SIGNAL,
            name,
            decl,
            net_type=net_type or None,
            type_text=type_text or None,
            unpacked_dims=unpacked or None,
            is_net=declared_net,
            attributes=attributes,
            shared=shared,
            members=self._members_in_place(type_node),
        )
        if in_body:
            self.scope.signals.setdefault(name, []).append((signal, declared))

    @staticmethod
    def _in_unit_body(node: TSNode) -> bool:
        """Whether *node* is an item of its design unit's own scope: not of a
        generate block, a procedural block or a subroutine, whose names hide
        the unit's."""
        parent = node.parent
        while parent is not None and parent.type in _UNIT_ITEM_TYPES:
            parent = parent.parent
        return parent is not None and parent.type in _UNIT_DECL_TYPES

    def _decl_init_dataflow(self, decl: TSNode, name: str) -> None:
        """``wire x = expr;`` — the LRM-equivalent continuous assign."""
        expr = self._child(decl, "expression", "constant_expression")
        if expr is None:
            return
        origin = self._origin(decl)
        proc = self._new_node(
            NodeKind.PROCESS,
            f"assign@{origin.line}",
            decl,
            style="continuous_assign",
            decl_init=True,
        )
        self._dataflow_ref(EdgeKind.DRIVES, proc.id, name, decl, role="lhs")
        idents: list[TSNode] = []
        self._collect_signal_idents(expr, idents)
        seen: set[str] = set()
        for ident in idents:
            root = self._hier_root(ident)
            if root and root not in seen:
                seen.add(root)
                self._dataflow_ref(EdgeKind.READS, proc.id, root, ident, role="rhs")
        for (root, where), sure in self._called_reads(expr):
            if where is None and root in seen:
                continue
            self._dataflow_ref(
                EdgeKind.READS,
                proc.id,
                root,
                expr,
                None if sure else CONFIDENCE_AMBIGUOUS,  # of a skipped branch (#575)
                role="call",
                blocks=None if where is None else list(where),
            )
        op, data, index = self._rhs_facts(expr)
        fixed = self._fixed_genvars(decl, None, expr, data)
        proc.attrs["assigns"] = [[name, op, list(data), [n for n in index if n not in fixed]]]
        self._loop_parts = {name: {""}}
        self._note_loop_parts(decl, None, expr, data, {}, ())
        self._loop_index_facts(proc, decl)
        self._copies.process(proc, False, ()).copies.append((name, self._text(expr)))
        proc.attrs["cond_reads"] = []
        picks: dict[tuple[str, str], list[TSNode]] = {}
        self._pick_points(expr, picks)
        self._record_select_drops(proc, picks, idents, set(), self._call_reads(expr))
        self._record_elements(proc, expr, seen - self._call_reads(expr), set())
        parts: _Parts = {}
        for ident in idents:
            self._add_part(parts, self._hier_root(ident), ident, self._loop_genvars(decl))
        for root in self._call_reads(expr):
            self._add_part(parts, root, None)
        if held := _known_parts(parts):
            proc.attrs["parts"] = {"r": held}
        pair = self._alias_pair(name, expr)
        self._alias_facts(proc, decl, [pair] if pair is not None else [])
        self._move_facts(proc, decl, [self._move(name, expr)])
        if pair is None and (gate := self._gate_fact(name, expr)) is not None:
            proc.attrs["gate_terms"] = [gate]
        elif pair is None:
            self._part_copy(proc, decl, name, self._text(expr))
            if (mux := self._mux_fact(name, expr)) is not None:
                proc.attrs["mux_terms"] = [mux]

    def _attribute_instances(self, decl: TSNode) -> dict[str, str] | None:
        """``(* NAME = value *)`` instances right before a declaration (#190).

        ``{NAME: value text}`` (``""`` for a bare ``(* NAME *)``), or None.
        Used as a synchronizer hint (``ASYNC_REG``), never as structure.
        """
        out: dict[str, str] = {}
        prev = decl.prev_sibling
        while prev is not None and prev.type == "attribute_instance":
            for spec in self._children(prev, "attr_spec"):
                ident = self._child(spec, *_IDENTIFIER_TYPES)
                if ident is None:
                    continue
                value = self._child(spec, "constant_expression")
                text = self._text(value).strip().strip('"') if value is not None else ""
                out.setdefault(self._text(ident), text)
            prev = prev.prev_sibling
        return dict(sorted(out.items())) or None

    def _on_continuous_assign(self, node: TSNode) -> None:
        if not self._in_dataflow_scope():
            return
        self._count_subtree_errors(node)
        origin = self._origin(node)
        proc = self._new_node(
            NodeKind.PROCESS, f"assign@{origin.line}", node, style="continuous_assign"
        )
        self._statement_dataflow(proc, node)
        aliases: list[list[str]] = []
        gates: list[list[Any]] = []
        muxes: list[list[str]] = []
        for assignments in self._children(node, "list_of_net_assignments"):
            for assignment in self._children(assignments, "net_assignment"):
                lvalue = self._child(assignment, "net_lvalue")
                expr = self._child(assignment, "expression")
                pair = self._net_alias(lvalue, expr)
                if pair is not None:
                    aliases.append(pair)
                elif (gate := self._net_gate(lvalue, expr)) is not None:
                    gates.append(gate)
                elif lvalue is not None and expr is not None:
                    self._part_copy(proc, node, self._text(lvalue), self._text(expr))
                    if (mux := self._net_mux(lvalue, expr)) is not None:
                        muxes.append(mux)
        self._alias_facts(proc, node, aliases)
        if gates:
            proc.attrs["gate_terms"] = gates
        if muxes:
            proc.attrs["mux_terms"] = muxes
        names = " ".join(
            [*(n for p in aliases for n in p), *(f"{g[0]} {' '.join(g[1])}" for g in gates)]
        )
        if names and (loops := self._loop_facts(node, names)):
            proc.attrs.setdefault("loops", loops)

    def _part_copy(self, proc: Node, site: TSNode, lhs: str, rhs: str) -> None:
        """Record in ``attrs["part_copies"]`` (``[[lhs, rhs], ...]``) an ``assign``
        that copies or gates parts of nets: ``ck[0] = ca``, ``ck = {cb, ca}``,
        ``gck[i] = clk & en[i]`` (:func:`~hdl_kgraph.graph.selects.read_net_expr`)."""
        left = "".join(without_comments(lhs).split())
        right = " ".join(without_comments(rhs).split())
        if not is_part_copy(left, right):
            return
        proc.attrs.setdefault("part_copies", []).append([left, right])
        if self._in_conditional_generate(site):
            proc.attrs["cond_generate"] = True
        text = " ".join(word for pair in proc.attrs["part_copies"] for word in pair)
        if loops := self._loop_facts(site, text):
            proc.attrs["loops"] = loops

    def _on_gate(self, node: TSNode) -> None:
        """A gate or switch primitive: one combinational PROCESS per instance (#239).

        Named ``<type>@<line>`` (``attrs``: ``style="gate"``, ``gate``, and
        ``instance`` when named). The grammar labels each terminal: outputs
        (the first, or every one but the last for ``not``/``buf``) are driven,
        inputs, enables and MOS controls read, and a pass switch's inout
        terminals both. A pull gate drives a constant and is skipped. The
        register-transfer facts follow ``assign``: ``buf`` of a bare name is a
        copy (and a whole-net copy, ``net_aliases``), a bidirectional ``tran``
        copies each side onto the other, anything else is ``logic``; an
        AND/OR/NOT gate of bare names records its ``gate_terms`` (#216).
        """
        if not self._in_dataflow_scope():
            return
        self._count_subtree_errors(node)
        type_node = node.children[0] if node.children else None
        gate = self._text(type_node).strip() if type_node is not None else ""
        if not gate or gate.startswith("pull"):
            return
        for inst in node.children:
            if inst.type not in _GATE_INSTANCE_TYPES:
                continue
            self._gate_process(gate, inst)

    def _gate_process(self, gate: str, inst: TSNode) -> None:
        name_node = self._child(inst, "name_of_instance")
        inst_name = self._identifier(name_node) if name_node is not None else ""
        origin = self._origin(inst)
        proc = self._new_node(
            NodeKind.PROCESS,
            f"{gate}@{origin.line}",
            inst,
            style="gate",
            gate=gate,
            instance=inst_name or None,
        )
        outs: list[TSNode] = []
        sides: list[TSNode] = []  # inout terminals of a pass switch
        inputs: list[TSNode] = []
        for term in inst.children:
            if term.type == "output_terminal":
                outs.extend(self._children(term, "net_lvalue"))
            elif term.type == "inout_terminal":
                sides.extend(self._children(term, "net_lvalue"))
            elif term.type in _GATE_INPUT_TERMINALS:
                inputs.extend(self._children(term, "expression"))
        # ``buf (o, `ifdef X a `else b `endif);``: `a` is the last one of a compile, too.
        early: list[TSNode] = []
        if gate in ("buf", "not") and inputs:
            last = self._branches(inputs[-1])
            early = [lvalue for lvalue in outs if not same_compile(self._branches(lvalue), last)]
            outs = [lvalue for lvalue in outs if lvalue not in early]

        def roots(lvalue: TSNode) -> list[str]:
            found: list[TSNode] = []
            self._lvalue_roots(lvalue, found)
            return [self._root_name(n) for n in found]

        def lvalue_index(lvalue: TSNode) -> set[str]:
            found: list[TSNode] = []
            self._lvalue_roots(lvalue, found)
            ids = {n.id for n in found}
            idents: list[TSNode] = []
            self._collect_signal_idents(lvalue, idents)
            return {self._hier_root(n) for n in idents if n.id not in ids}

        # A generate loop's genvar in a terminal's select is a constant there.
        genvars = self._loop_genvars(inst)
        emitted: set[tuple[EdgeKind, str]] = set()

        def emit(kind: EdgeKind, name: str, site: TSNode, role: str) -> None:
            if name and name not in genvars and (kind, name) not in emitted:
                emitted.add((kind, name))
                self._dataflow_ref(kind, proc.id, name, site, role=role)

        data: set[str] = set()
        index: set[str] = set()
        ops: list[str] = []
        for expr in inputs:
            op, d, i = self._rhs_facts(expr)
            ops.append(op)
            data.update(d)
            index.update(i)
            idents: list[TSNode] = []
            self._collect_signal_idents(expr, idents)
            for ident in idents:
                emit(EdgeKind.READS, self._hier_root(ident), ident, "rhs")
        for lvalue in early:
            ops.append("copy")
            data.update(roots(lvalue))
            index |= lvalue_index(lvalue)
            for name in [*roots(lvalue), *sorted(lvalue_index(lvalue))]:
                emit(EdgeKind.READS, name, lvalue, "rhs")
        called: set[str] = set()  # what the functions called in the inputs read
        for expr in inputs:
            for (name, where), sure in self._called_reads(expr):
                called.add(name)
                if where is None and (EdgeKind.READS, name) in emitted:
                    continue
                self._dataflow_ref(
                    EdgeKind.READS,
                    proc.id,
                    name,
                    expr,
                    None if sure else CONFIDENCE_AMBIGUOUS,  # of a skipped branch (#575)
                    role="call",
                    blocks=None if where is None else list(where),
                )
        out_index: set[str] = set()
        for lvalue in [*outs, *sides]:
            out_index |= lvalue_index(lvalue)
            for name in roots(lvalue):
                emit(EdgeKind.DRIVES, name, lvalue, "lhs")
        index -= genvars
        out_index -= genvars
        for lvalue in sides:
            for name in roots(lvalue):
                emit(EdgeKind.READS, name, lvalue, "rhs")
        for name in sorted(out_index):
            emit(EdgeKind.READS, name, inst, "rhs")
        facts: set[tuple[str, str, tuple[str, ...], tuple[str, ...]]] = set()
        out_op = "logic"
        if gate in ("buf", "not") and len(set(ops)) == 1 and ops[0] in _MOVES:
            out_op = ops[0] if gate == "buf" or ops[0] == "not" else "invert"
        for lvalue in outs:
            for name in roots(lvalue):
                facts.add(
                    (
                        name,
                        out_op,
                        tuple(sorted(data - {name})),
                        tuple(sorted(index | out_index)),
                    )
                )
        side_names = [roots(lvalue) for lvalue in sides]
        for k, names in enumerate(side_names):
            other = {n for j, ns in enumerate(side_names) if j != k for n in ns}
            for name in names:
                facts.add(
                    (
                        name,
                        "copy" if not inputs else "logic",
                        tuple(sorted((other | data) - {name})),
                        tuple(sorted(index | out_index)),
                    )
                )
        proc.attrs["assigns"] = [[lhs, op, list(d), list(i)] for lhs, op, d, i in sorted(facts)]
        if out_op == "copy":
            self._copies.process(proc, False, ()).copies.extend(
                (self._text(lvalue), self._text(expr))
                for lvalue in outs
                for expr in [*early, *inputs]
            )
        proc.attrs["cond_reads"] = []
        picks: dict[tuple[str, str], list[TSNode]] = {}
        for expr in inputs:
            self._pick_points(expr, picks)
        if gate in ("and", "nand", "or", "nor"):
            # A primitive's terminals are scalar: ``~s`` is a 1-bit test too.
            self._pick_operands(inputs, gate in ("or", "nor"), True, picks)
        in_idents: list[TSNode] = []
        for expr in inputs:
            self._collect_signal_idents(expr, in_idents)
        keep = out_index | genvars | called | {n for lv in [*sides, *early] for n in roots(lv)}
        self._record_select_drops(proc, picks, in_idents, set(), keep)
        gate_reads = {name for kind, name in emitted if kind is EdgeKind.READS} - called
        self._record_elements(proc, inst, gate_reads, set())
        parts: dict[str, _Parts] = {"r": {}, "w": {}}
        for ident in in_idents:
            self._add_part(parts["r"], self._hier_root(ident), ident, genvars)
        for name in out_index | called:
            self._add_part(parts["r"], name, None)
        for lvalue in [*outs, *sides, *early]:
            targets: list[TSNode] = []
            self._lvalue_roots(lvalue, targets)
            for at in targets:
                name = self._root_name(at)
                for key in ("w", "r") if lvalue in sides else ("r" if lvalue in early else "w",):
                    self._add_part(parts[key], name, at, genvars)
        if known := {key: held for key, found in parts.items() if (held := _known_parts(found))}:
            proc.attrs["parts"] = known
        # Bare-name forms are the #198 / #216 facts of the equivalent assign.
        bare_outs = [self._bare_lvalue(lv) for lv in outs]
        bare_ins = [self._bare_name(expr) for expr in inputs]
        bare_ins += [self._bare_lvalue(lvalue) for lvalue in early]
        if not all(bare_outs) or not all(bare_ins) or not bare_ins:
            return
        if gate == "buf" and len(bare_ins) == 1:
            pairs = [[o, bare_ins[0]] for o in bare_outs if o != bare_ins[0]]
            self._alias_facts(proc, inst, pairs)
        elif gate in _GATE_TERM_TYPES:
            terms = list(dict.fromkeys(bare_ins))
            gates = [[o, terms] for o in bare_outs if o not in terms]
            if gates:
                proc.attrs["gate_terms"] = gates
            if gate == "not" and len(terms) == 1:
                self._move_facts(proc, inst, [[o, terms[0], True] for o, _terms in gates])

    # -- tied selects (#236) ------------------------------------------------- #

    def _record_select_drops(
        self,
        proc: Node,
        picks: dict[tuple[str, str], list[TSNode]],
        idents: list[TSNode],
        skip_ids: set[int],
        keep: set[str],
    ) -> None:
        """Record ``attrs["select_drops"]`` (:meth:`_select_drops`), if any."""
        if drops := self._select_drops(picks, idents, skip_ids, keep):
            proc.attrs["select_drops"] = drops

    def _select_drops(
        self,
        picks: dict[tuple[str, str], list[TSNode]],
        idents: list[TSNode],
        skip_ids: set[int],
        keep: set[str],
    ) -> list[list[Any]]:
        """``[[select, value, [names]], ...]`` (#236), the names a process no
        longer reads when the net *select* is tied to *value*
        (``"0"``/``"1"``) — those read only in the operands, branches and case
        items that value does not pick (*picks*, :meth:`_pick_points`).
        The value :data:`~hdl_kgraph.graph.selects.SOME_BIT` is for a select of
        several bits, of which one is 1 (#693): there only where that does not pick
        what a one-bit select tied to 1 does (``s == 1'b1``, ``~s``, a ``case``).
        *idents* are the process's read sites (*skip_ids* the driven ones among
        them); *keep* names are never dropped (locals, a callee's own reads)."""
        if not picks:
            return []
        read = [n for n in idents if n.id not in skip_ids]
        every = {self._hier_root(n) for n in read}
        found: dict[tuple[str, str], list[str]] = {}
        for (sel, value), nodes in picks.items():
            spans = [(n.start_byte, n.end_byte) for n in nodes]
            kept = {
                self._hier_root(n)
                for n in read
                if not any(lo <= n.start_byte and n.end_byte <= hi for lo, hi in spans)
            }
            found[sel, value] = sorted(every - kept - keep - {sel, ""})
        out: list[list[Any]] = []
        for (sel, value), drops in found.items():
            if drops and value != SOME_BIT:
                out.append([sel, value, drops])
                if value == "1" and (some := found.get((sel, SOME_BIT), [])) != drops:
                    out.append([sel, SOME_BIT, some])
        return sorted(out)

    def _bit_literal(self, node: TSNode) -> str | None:
        node = self._strip_parens(node)
        return _BIT_LITERALS.get(re.sub(r"\s+", "", self._text(node)).lower())

    def _select_test(self, node: TSNode, tilde: bool = True) -> tuple[str, str, bool] | None:
        """``(name, value, any width)`` when *node* is true exactly when the net *name*
        equals *value* (#236): ``s``, ``!s``, ``~s`` (when *tilde*: a
        self-determined context), ``s == 1'b0``, ``s != 1``, parentheses
        transparent. That is for a select of one bit; one of *any width* has the
        value 1 here as soon as one of its bits is 1 (#693), but not in ``~s`` or
        ``s == 1'b1``. All bits 0 is the value 0 in each of them."""
        if node.type == "cond_predicate":
            inner = node.children
            return self._select_test(inner[0], tilde) if len(inner) == 1 else None
        node = self._strip_parens(node)
        name = self._bare_name(node)
        if name:
            return name, "1", True
        if node.type != "expression":
            return None
        kids = node.children
        if len(kids) == 2 and kids[0].type == "unary_operator":
            op = self._text(kids[0]).strip()
            if op == "!" or (op == "~" and tilde):
                found = self._select_test(kids[1], op == "!" or tilde)
                if found is None:
                    return None
                return found[0], _flip_bit(found[1]), found[2] and op == "!"
            return None
        if len(kids) == 3 and (op := self._text(kids[1]).strip()) in _EQ_OPS:
            for named, lit in ((kids[0], kids[2]), (kids[2], kids[0])):
                name, value = self._bare_name(named), self._bit_literal(lit)
                if name and value is not None:
                    return name, _flip_bit(value) if _EQ_OPS[op] else value, value == "0"
        return None

    def _pick_points(self, region: TSNode, out: dict[tuple[str, str], list[TSNode]]) -> None:
        """Collect, per ``(select, value)``, the subtrees of *region* a select
        tied to that value does not pick (#236): the other operand of a
        ``?:``; the arms of an ``if``/``else if`` chain after the one it takes,
        and the ones it skips; the items of a ``case`` on the select other
        than the one it matches (``default`` when none does); and the other
        operands of an ``&``/``&&`` chain with an operand it makes false, or
        of an ``||`` chain with one it makes true."""
        stack = [region]
        while stack:
            node = stack.pop()
            stack.extend(node.children)
            if node.type == "conditional_expression":
                kids = node.children
                if len(kids) == 5 and kids[1].type == "?" and kids[3].type == ":":
                    test = self._select_test(kids[0])
                    if test is not None:
                        self._pick(out, test, [kids[4]])
                        self._pick(out, test, [kids[2]], flip=True)
            elif node.type == "conditional_statement":
                self._pick_if(node, out)
            elif node.type == "case_statement":
                self._pick_case(node, out)
            elif node.type == "expression":
                kids = node.children
                if len(kids) != 3:
                    continue
                op = self._text(kids[1]).strip()
                if op not in _AND_OPS and op not in _OR_OPS:
                    continue
                parent = node.parent
                if parent is not None and parent.type == "expression":
                    pk = parent.children
                    if len(pk) == 3 and self._text(pk[1]).strip() == op:
                        continue  # folded with the chain it belongs to
                self._pick_operands(self._chain(node, op), op in _OR_OPS, op != "&", out)

    @staticmethod
    def _pick(
        out: dict[tuple[str, str], list[TSNode]],
        test: tuple[str, str, bool],
        nodes: list[TSNode],
        flip: bool = False,
    ) -> None:
        """Add the *nodes* that *test* does not pick when it is true (false, with
        *flip*)."""
        sel, when, any_width = test
        value = _flip_bit(when) if flip else when
        out.setdefault((sel, value), []).extend(nodes)
        if value == "1" and any_width:
            out.setdefault((sel, SOME_BIT), []).extend(nodes)

    def _chain(self, node: TSNode, op: str) -> list[TSNode]:
        """The operands of the maximal *op* chain rooted at *node*."""
        kids = node.children
        if node.type == "expression" and len(kids) == 3 and self._text(kids[1]).strip() == op:
            return [*self._chain(kids[0], op), *self._chain(kids[2], op)]
        return [node]

    def _pick_operands(
        self,
        operands: list[TSNode],
        is_or: bool,
        tilde: bool,
        out: dict[tuple[str, str], list[TSNode]],
    ) -> None:
        """An AND (OR) of *operands*: an operand a tied select makes false
        (true) decides it, so the others are not picked (#236)."""
        for k, operand in enumerate(operands):
            test = self._select_test(operand, tilde)
            if test is None:
                continue
            others = [o for j, o in enumerate(operands) if j != k]
            self._pick(out, test, others, flip=not is_or)

    def _pick_if(self, node: TSNode, out: dict[tuple[str, str], list[TSNode]]) -> None:
        arms: list[tuple[TSNode | None, TSNode]] = []
        cond: TSNode | None = None
        for child in node.children:
            if child.type == "cond_predicate":
                cond = child
            elif child.type in ("statement_or_null", "statement"):
                arms.append((cond, child))
                cond = None
        tests = [None if c is None else self._select_test(c) for c, _s in arms]
        for sel in sorted({t[0] for t in tests if t is not None}):
            for value in ("0", "1", SOME_BIT):
                pruned: list[TSNode] = []
                for k, ((cond_node, stmt), test) in enumerate(zip(arms, tests, strict=True)):
                    if cond_node is None or test is None or test[0] != sel:
                        break
                    if value == SOME_BIT and not test[2]:
                        break
                    if test[1] == ("0" if value == "0" else "1"):
                        for later, later_stmt in arms[k + 1 :]:
                            pruned.extend(n for n in (later, later_stmt) if n is not None)
                        break
                    pruned.append(stmt)
                if pruned:
                    out.setdefault((sel, value), []).extend(pruned)

    def _pick_case(self, node: TSNode, out: dict[tuple[str, str], list[TSNode]]) -> None:
        keyword = self._child(node, "case_keyword")
        selector = self._child(node, "case_expression")
        if keyword is None or selector is None or self._text(keyword).strip() != "case":
            return
        inner = selector.children
        sel = self._bare_name(inner[0]) if len(inner) == 1 else ""
        if not sel:
            return
        items: list[tuple[set[str] | None, TSNode]] = []  # None: default
        for item in self._children(node, "case_item"):
            body = self._child(item, "statement_or_null", "statement")
            if body is None:
                return
            labels = self._children(item, "case_item_expression")
            if not labels:
                items.append((None, body))
                continue
            values = {self._bit_literal(label) for label in labels}
            if None in values:
                return  # not a plain 1-bit case on the select
            items.append(({v for v in values if v is not None}, body))
        for value in ("0", "1"):
            taken = next((b for vals, b in items if vals is not None and value in vals), None)
            if taken is None:
                taken = next((b for vals, b in items if vals is None), None)
            pruned = [b for _vals, b in items if b is not taken]
            if pruned:
                out.setdefault((sel, value), []).extend(pruned)
        # Some bit is 1 (#693): only an item for 0 alone is surely not picked.
        out.setdefault((sel, SOME_BIT), []).extend(b for vals, b in items if vals == {"0"})

    def _bare_lvalue(self, lvalue: TSNode) -> str:
        kids = lvalue.children
        if len(kids) == 1 and kids[0].type in _IDENTIFIER_TYPES:
            return self._text(kids[0])
        return ""

    def _net_alias(self, lvalue: TSNode | None, expr: TSNode | None) -> list[str] | None:
        """``[lhs, rhs]`` when an assignment is a whole-net copy (#198), else None.

        Both sides must be a bare, unhierarchical identifier: no select, no
        concatenation, no operator. Parentheses are transparent.
        """
        if lvalue is None or expr is None:
            return None
        kids = [c for c in lvalue.children if c.type not in _SCOPE_TYPES]
        if len(kids) != 1 or kids[0].type not in _IDENTIFIER_TYPES:
            return None
        return self._alias_pair(self._root_name(kids[0]), expr)

    def _net_gate(self, lvalue: TSNode | None, expr: TSNode | None) -> list[Any] | None:
        """``[lhs, [terms]]`` when an assignment is a bare AND/OR gate (#216), else None.

        The LHS is a bare identifier and the RHS combines bare identifiers with
        ``&`` / ``|`` / ``&&`` / ``||`` and the inversions ``~`` / ``!`` only
        (parentheses transparent): ``clk & en``, ``clk | ~en``,
        ``~(~clk | en)``, ``~clk``. No select, literal, mux or other operator.
        The clock analysis decides which term, if any, is a clock
        (:func:`hdl_kgraph.graph.clocks.gate_sources`).
        """
        if lvalue is None or expr is None:
            return None
        kids = [c for c in lvalue.children if c.type not in _SCOPE_TYPES]
        if len(kids) != 1 or kids[0].type not in _IDENTIFIER_TYPES:
            return None
        return self._gate_fact(self._root_name(kids[0]), expr)

    def _gate_fact(self, lhs: str, expr: TSNode) -> list[Any] | None:
        terms: list[str] = []
        if not lhs or not self._gate_terms(expr, terms) or lhs in terms:
            return None
        return [lhs, list(dict.fromkeys(terms))]

    def _net_mux(self, lvalue: TSNode, expr: TSNode) -> list[str] | None:
        """:meth:`_mux_fact` of an assignment whose LHS is a bare identifier."""
        kids = [c for c in lvalue.children if c.type not in _SCOPE_TYPES]
        if len(kids) != 1 or kids[0].type not in _IDENTIFIER_TYPES:
            return None
        return self._mux_fact(self._root_name(kids[0]), expr)

    def _mux_fact(self, lhs: str, expr: TSNode) -> list[str] | None:
        """``[lhs, select, value, picked, other]`` when *expr* is a ``?:`` of two bare
        identifiers on a select test (:meth:`_select_test`, any width): a select
        tied to *value* passes *picked*, tied to the other value *other* (#819).
        The clock analysis reads it only for a clock whose select is tied."""
        expr = self._strip_parens(expr)
        if not lhs or expr.type != "conditional_expression":
            return None
        kids = expr.children
        if len(kids) != 5 or kids[1].type != "?" or kids[3].type != ":":
            return None
        test = self._select_test(kids[0])
        picked, other = self._bare_name(kids[2]), self._bare_name(kids[4])
        if test is None or not test[2] or not picked or not other:
            return None
        sel, value, _any = test
        if lhs in (sel, picked, other) or sel in (picked, other):
            return None
        return [lhs, sel, value, picked, other]

    def _gate_terms(self, node: TSNode, out: list[str]) -> bool:
        """Append the identifiers of an AND/OR/NOT tree to *out*; False if *node*
        is anything else. A bare identifier alone is not a gate (that is a
        whole-net copy, #198): the caller only gets here when it is not one."""
        node = self._strip_parens(node)
        name = self._bare_name(node)
        if name:
            out.append(name)
            return True
        kids = node.children
        if node.type != "expression":
            return False
        if len(kids) == 2 and kids[0].type == "unary_operator":
            if self._text(kids[0]).strip() not in ("~", "!"):
                return False
            return self._gate_terms(kids[1], out)
        if len(kids) == 3 and self._text(kids[1]).strip() in ("&", "|", "&&", "||"):
            return self._gate_terms(kids[0], out) and self._gate_terms(kids[2], out)
        return False

    def _alias_pair(self, lhs: str, expr: TSNode) -> list[str] | None:
        rhs = self._bare_name(expr)
        return [lhs, rhs] if lhs and rhs and rhs != lhs else None

    def _move(self, lhs: str, expr: TSNode) -> list[Any] | None:
        """``[lhs, rhs, inverted]`` when *expr* is a bare identifier behind any
        number of ``~`` and ``!`` (#428), else None. For one bit the two are the
        same; the linked design knows the widths."""
        inverted = False
        while True:
            expr = self._strip_parens(expr)
            if rhs := self._bare_name(expr):
                return [lhs, rhs, inverted] if lhs and rhs != lhs else None
            kids = expr.children
            if expr.type != "expression" or len(kids) != 2 or kids[0].type != "unary_operator":
                return None
            if self._text(kids[0]).strip() not in ("~", "!"):
                return None
            inverted, expr = not inverted, kids[1]

    def _record_copies(
        self, proc: Node, assignments: list[TSNode], variable: Container[str]
    ) -> None:
        """Record in ``attrs["copies"]`` (``[[lhs, rhs], ...]``) what a combinational
        process without conditions copies (#664), when a part of a net is among it
        (``v = {b, a};``): all assignments to the nets that it only copies to. Nothing
        when a name of them is *variable*, such as a local or the variable of a loop."""
        facts = [(fact[0], fact[1] in ("copy", "invert")) for fact in proc.attrs["assigns"]]
        copied = {name for name, plain in facts if plain} - {n for n, plain in facts if not plain}
        out: list[list[str]] = []
        for assignment in assignments:
            lvalue = self._child(assignment, "variable_lvalue", "net_lvalue")
            expr = self._child(assignment, "expression")
            if lvalue is None or expr is None:
                return
            left = "".join(without_comments(self._text(lvalue)).split())
            right = " ".join(without_comments(self._text(expr)).split())
            if any(word in variable for word in _WORD_RE.findall(f"{left} {right}")):
                return
            if copied.intersection(fact[0] for fact in self._assign_facts(assignment, set())):
                out.append([left, right])
        if any(is_part_copy(left, right) for left, right in out):
            proc.attrs["copies"] = out

    def _move_facts(self, proc: Node, site: TSNode, moves: Iterable[list[Any] | None]) -> None:
        """Record ``attrs["moves"]`` (#428): *moves*, less the whole-net copies
        in ``net_aliases``. One in an ``if``/``case`` generate construct is left
        out: in the other branch something unknown may drive the net."""
        known = [[lhs, rhs, False] for lhs, rhs in proc.attrs.get("net_aliases") or ()]
        found = [move for move in moves if move is not None and move not in known]
        # The grammar has an error for ``~~a``, beside an expression ``a`` or ``~a``.
        if found and not site.has_error and not self._in_conditional_generate(site):
            proc.attrs["moves"] = found

    def _record_moves(
        self, proc: Node, site: TSNode, assignments: list[TSNode], locals_: set[str]
    ) -> None:
        """The :meth:`_move_facts` of the unconditional *assignments* of a
        combinational process: of the nets that it assigns once, as a whole."""
        if proc.attrs.get("style") == "initial":
            return
        written = [n for a in assignments for n in {f[0] for f in self._assign_facts(a, set())}]
        copies = proc.attrs.get("style") != "continuous_assign"  # else in `net_aliases`
        moves: list[list[Any] | None] = []
        for assignment in assignments:
            lvalue = self._child(assignment, "variable_lvalue", "net_lvalue")
            expr = self._child(assignment, "expression")
            op = self._child(assignment, "assignment_operator")
            if lvalue is None or expr is None or (op is not None and self._text(op).strip() != "="):
                continue
            targets = {self._bare_lvalue(lvalue)} - {""} or self._whole_targets(lvalue)
            move = self._move(targets.pop(), expr) if len(targets) == 1 else None
            if move is None or written.count(move[0]) != 1 or locals_.intersection(move[:2]):
                continue
            if copies or not self._bare_name(expr):
                moves.append(move)
        self._move_facts(proc, site, moves)

    def _alias_facts(self, proc: Node, site: TSNode, aliases: list[list[str]]) -> None:
        """Record whole-net copies (``attrs["net_aliases"]``, #198).

        A copy inside an ``if``/``case`` generate construct is also stamped
        ``attrs["cond_generate"]``: generate conditions are not elaborated, so
        the clock analysis must not take that copy as fact (a stub PLL's
        ``assign core_clk = pll_clk;`` branch would merge a PLL output with its
        reference).
        """
        if not aliases:
            return
        proc.attrs["net_aliases"] = aliases
        if self._in_conditional_generate(site):
            proc.attrs["cond_generate"] = True

    @staticmethod
    def _in_conditional_generate(node: TSNode) -> bool:
        parent = node.parent
        while parent is not None and parent.type not in _UNIT_DECL_TYPES:
            if parent.type == "conditional_generate_construct":
                return True
            parent = parent.parent
        return False

    # -- always blocks, clocks, resets (M5) -----------------------------------------

    def _event_entries(self, event_control: TSNode | None) -> list[dict[str, object]] | None:
        """Explicit sensitivity entries, or None for ``@*``/no event control."""
        if event_control is None:
            return None
        clocking = self._child(event_control, "clocking_event")
        if clocking is None:
            return None  # @* / @(*)
        entries = self._event_entries_from_clocking(clocking)
        if not entries:
            # ``@cb`` — a named event or clocking block.
            ident = self._child(clocking, "hierarchical_identifier", *_IDENTIFIER_TYPES)
            if ident is not None:
                name = self._hier_root(ident)
                entries.append({"edge": None, "name": name, "term": self._text(ident)})
        out: list[dict[str, object]] = []
        for entry in entries:
            terms = () if entry["edge"] else self._block_event(clocking, str(entry["term"]))
            out += [
                {"edge": edge, "name": hier_name(hier_steps(term)), "term": term}
                for edge, term in terms
            ] or [entry]
        return out

    def _block_event(self, node: TSNode, text: str, depth: int = 0) -> list[tuple[str, str]]:
        """The edges ``(edge, net)`` that ``@(text)`` at *node* waits for if *text* names a
        clocking block, ``cb`` or ``b.cb``: those of the block's own event (#721)."""
        owner = self._path_owner(node, text) if depth < MAX_THROUGH else None
        if owner is None:
            return []
        name, path, units = owner
        found: set[tuple[str, str]] = set()
        for unit in sorted(units):
            blocks = self._unit_blocks(unit, node)
            if blocks is None:
                key = f"@{unit}.{name}"
                self._event_wanted.add(key)
                tasks = self._extern_tasks.get(key, ())
                for task in () if isinstance(tasks, str) else tasks:
                    found.update(task.event)
            own, self._unit_name = self._unit_name, unit
            for block in (blocks or {}).get(name, ()):
                found.update(self._own_event(block, depth + 1))
            self._unit_name = own
        return sorted((edge, _behind(path, term) if path else term) for edge, term in found)

    def _own_event(self, block: TSNode, depth: int = 0) -> list[tuple[str, str]]:
        """The edges ``(edge, net)`` of the event of the clocking block *block*."""
        event = self._child(block, "clocking_event")
        out: list[tuple[str, str]] = []
        for entry in [] if event is None else self._event_entries_from_clocking(event):
            term = str(entry["term"])
            if not hier_steps(term):
                continue
            if entry["edge"]:
                out.append((str(entry["edge"]), term))
            else:  # ``clocking cb1 @(cb0)``
                out += self._block_event(block, term, depth)
        return out

    def _unit_blocks(self, name: str, node: TSNode) -> dict[str, list[TSNode]] | None:
        """The clocking blocks of the design unit *name*, if the file of *node* has it."""
        if self._blocks_here is None:
            self._blocks_here = {}
            units: list[TSNode] = []
            self._find_all(self._root(node), _CALLED_UNITS, units)
            for unit in units:
                held = self._blocks_here.setdefault(self._declared_unit(unit), {})
                blocks: list[TSNode] = []
                self._find_all(unit, frozenset({"clocking_declaration"}), blocks)
                for block in blocks:
                    held.setdefault(self._identifier(block), []).append(block)
        return self._blocks_here.get(name)

    def _first_conditional(self, node: TSNode | None) -> TSNode | None:
        """The ``if`` that *node* (a statement) starts with, looking through
        ``begin``/``end`` to the block's first statement; else None."""
        for _ in range(16):  # bounded: statement nesting is shallow here
            if node is None:
                return None
            if node.type == "conditional_statement":
                return node
            if node.type in ("statement_or_null", "statement", "statement_item"):
                node = next((c for c in node.children if c.is_named), None)
            elif node.type == "seq_block":
                node = self._child(node, "statement_or_null", "statement")
            else:
                return None
        return None

    def _reset_tests(self, event_control: TSNode | None) -> list[str]:
        """Nets the outermost ``if``/``else if`` chain of an always body tests
        in the async-reset form (``if (!rst)``, ``if (rst == 1'b0)``), in order;
        the chain stops at the first condition of any other shape (#212).

        The grammar keeps an ``else if`` chain flat — one
        ``conditional_statement`` with a ``cond_predicate`` per branch — and an
        ``else begin if ... end`` nests one; both are followed.
        """
        if event_control is None or event_control.parent is None:
            return []
        body = self._child(event_control.parent, "statement_or_null", "statement")
        cond = self._first_conditional(body)
        tested: list[str] = []
        while cond is not None:
            branch: TSNode | None = None
            after_else = False
            for child in cond.children:
                if child.type == "cond_predicate":
                    name = reset_test_term(self._text(child))
                    if name is None:
                        return tested
                    tested.append(name)
                    after_else = False
                elif child.type == "else":
                    after_else = True
                elif after_else and child.type in ("statement_or_null", "statement"):
                    branch = child  # a final plain ``else``: may nest another if
            cond = self._first_conditional(branch)
        return tested

    def _drives_a_net(self, body: TSNode) -> bool:
        """Whether *body* assigns anything, itself or by a call."""
        assignments = self._assignments(body)
        if assignments:
            return True
        flows = [self._call_flow(call, callee) for call, callee in self._known_calls(body)]
        return any(flow.driven or flow.effects.writes for flow in flows)

    def _delayed_assignment(self, node: TSNode) -> bool:
        """Whether the timing control *node* is a delay before a nonblocking
        assignment, the clock-to-output delay of a flop."""
        if self._child(node, "delay_control") is None:
            return False
        inner = self._child(node, "statement_or_null", "statement")
        while inner is not None and inner.type in ("statement_or_null", "statement"):
            inner = next((c for c in inner.children if c.is_named), None)
        if inner is not None and inner.type == "statement_item":
            inner = next((c for c in inner.children if c.is_named), None)
        return inner is not None and inner.type == "nonblocking_assignment"

    def _unused_terms(
        self, body: TSNode, terms: list[dict[str, object]]
    ) -> list[dict[str, object]]:
        """Those of the event control's edge *terms* that the process *body*
        neither reads nor drives, itself or in a subroutine it calls (#631): the
        clock of a flop is the only one. All of them, so no answer, for a body
        that waits (``@(posedge x)``, ``#5;``, ``wait``), as a testbench does;
        a delayed assignment (``#1 q <= d;``) is no wait."""
        waits: list[TSNode] = []
        self._find_all(body, _WAIT_TYPES, waits)
        if not all(self._delayed_assignment(node) for node in waits):
            return terms
        idents: list[TSNode] = []
        self._collect_signal_idents(body, idents)
        used: dict[str, set[str | None]] = {}
        for ident in idents:
            used.setdefault(self._hier_root(ident), set()).add(
                net_term(self._text(self._whole_term(ident)))
            )
        for call, callee in self._known_calls(body):
            effects = self._call_flow(call, callee).effects
            for name in (*effects.reads, *effects.writes):
                used.setdefault(name, set()).add(None)

        def is_used(term: dict[str, object]) -> bool:
            # Another bit of its net (`v[1]` for `v[0]`) is not the term.
            bit = _BIT_TERM_RE.fullmatch(str(term["term"]))
            return any(
                bit is None or other is None or not _BIT_TERM_RE.fullmatch(other) or other == bit[0]
                for other in used.get(str(term["name"]), ())
            )

        return [t for t in terms if not is_used(t)]

    def _clock_reset_refs(
        self,
        src: Node,
        entries: list[dict[str, object]],
        site: TSNode,
        tested: Sequence[str] = (),
        body: TSNode | None = None,
    ) -> tuple[bool, set[str]]:
        """CLOCKED_BY/RESETS refs from edge-sensitivity terms.

        With several edge terms, structure decides before names (#212): a term
        the outermost ``if`` chain tests (*tested*, :meth:`_reset_tests`) is an
        asynchronous reset, as is a reset-named one, and a unique untested term
        is the clock. Structure is ignored if it would leave no clock at all. A
        term that is a part of a net (``negedge r_q[0]``) is the reset when that
        part or the whole net is tested, and when another part is, if nothing
        else is a reset (#622).

        Where that leaves no term or several for the clock, or one that *body*
        uses while a reset-named one is not used, the one term the body does not
        use is the clock and the others are asynchronous controls (#631,
        :meth:`_unused_terms`). Else the process has no clear clock, which its
        attr ``unclear_clock`` tells the build (the terms, for its warning).

        Returns (edge-clocked at 1.0, names already emitted as async RESETS) —
        the former enables the sync-reset name heuristic on the block's reads,
        the latter exempts the async resets from it.
        """
        edge_terms = [e for e in entries if e["edge"]]
        if not edge_terms:
            return False, set()
        if len(edge_terms) == 1:
            term = edge_terms[0]
            self._clock_parts(src, site, [term])
            self._dataflow_ref(
                EdgeKind.CLOCKED_BY,
                src.id,
                str(term["name"]),
                site,
                evidence="sensitivity",
                edge=term["edge"],
            )
            return True, set()
        named = [t for t in edge_terms if RESET_NAME_RE.search(str(t["name"]))]
        structural = [
            t for t in edge_terms if t not in named and (t["name"] in tested or t["term"] in tested)
        ]
        if not named and not structural:
            nets = {word[0] for test in tested if (word := _WORD_RE.match(test))}
            structural = [t for t in edge_terms if t["name"] in nets]
        if len(named) + len(structural) == len(edge_terms):
            structural = []  # every term "tested": not the template, no clock left
        resets = [t for t in edge_terms if t in named or t in structural]
        others = [t for t in edge_terms if t not in resets]
        by_use = False
        several = len({t["name"] for t in others}) != 1
        if (
            body is not None
            and (several or (named and not _CLOCK_WORD_RE.search(str(others[0]["name"]))))
            and self._drives_a_net(body)
        ):
            unused = self._unused_terms(body, edge_terms)
            if len({t["term"] for t in unused}) == 1 and (several or others[0] not in unused):
                by_use = True
                others = unused
                resets = [t for t in edge_terms if t not in unused]
            elif several:
                src.attrs["unclear_clock"] = sorted({str(t["term"]) for t in others or resets})
        reset_names = {str(t["name"]) for t in resets}
        for term in resets:
            self._dataflow_ref(
                EdgeKind.RESETS,
                src.id,
                str(term["name"]),
                site,
                # "reset_test": recognised by the if-template, not the name;
                # "body_read": by its use in the body (#631).
                evidence="reset_test"
                if term in structural
                else "sensitivity"
                if term in named
                else "body_read",
                edge=term["edge"],
                is_async=True,
                **({} if term["term"] == term["name"] else {"part": True}),
            )
        self._clock_parts(src, site, others)
        if len(others) == 1 or by_use:
            for term in others:
                self._dataflow_ref(
                    EdgeKind.CLOCKED_BY,
                    src.id,
                    str(term["name"]),
                    site,
                    evidence="sensitivity",
                    edge=term["edge"],
                )
            return True, reset_names
        for term in others:  # 0 or 2+ clock candidates: heuristic only
            self._dataflow_ref(
                EdgeKind.CLOCKED_BY,
                src.id,
                str(term["name"]),
                site,
                confidence=CONFIDENCE_HEURISTIC,
                evidence="ambiguous_sensitivity",
                edge=term["edge"],
            )
        return bool(resets), reset_names

    def _on_always(self, node: TSNode) -> None:
        if not self._in_dataflow_scope():
            self._visit_children(node)
            return
        self._count_subtree_errors(node)
        keyword = self._child(node, "always_keyword")
        style = self._text(keyword) if keyword is not None else "always"
        if "import" in self._text(node):  # in a block of it: as one of the unit (#704)
            imports: list[TSNode] = []
            self._find_all(node, frozenset({"package_import_declaration"}), imports)
            for each in imports:
                self._on_import(each)
        event_control = self._find_first(node, "event_control", max_depth=4)
        self._event_wanted = set()
        entries = self._event_entries(event_control)
        combinational = style in ("always_comb", "always_latch") or (
            event_control is not None and entries is None
        )
        origin = self._origin(node)
        proc = self._new_node(
            NodeKind.PROCESS,
            f"always@{origin.line}",
            node,
            style=style,
            sensitivity=entries and [{k: e[k] for k in ("edge", "name")} for e in entries],
            combinational=combinational or None,
        )
        clocked = False
        async_resets: set[str] = set()
        if entries:
            body = None
            if event_control is not None and event_control.parent is not None:
                body = self._child(event_control.parent, "statement_or_null", "statement")
            clocked, async_resets = self._clock_reset_refs(
                proc, entries, event_control or node, self._reset_tests(event_control), body
            )
        edged = any(entry["edge"] for entry in entries or ())
        reads = self._statement_dataflow(proc, node, clocked=edged)
        if self._event_wanted:
            called = {*proc.attrs.get("task_calls", ()), *self._event_wanted}
            proc.attrs["task_calls"] = sorted(called)
        self._edge_parts(proc, node, entries or ())
        # Conditions on an async/sync reset are not data the block depends on,
        # those on another part of its net are (#622).
        other_parts = self._other_parts(node, entries or [], async_resets)
        proc.attrs["cond_reads"] = [
            n
            for n in proc.attrs.get("cond_reads", [])
            if n in other_parts or (n not in async_resets and not RESET_NAME_RE.search(n))
        ]
        for entry in entries or ():
            if not entry["edge"] and str(entry["name"]) not in reads:
                self._dataflow_ref(
                    EdgeKind.READS, proc.id, str(entry["name"]), node, role="sensitivity"
                )
        if clocked:
            # Sync-reset heuristic: a reset-named signal read by a clocked block.
            for name in sorted(reads - async_resets):
                if RESET_NAME_RE.search(name):
                    for where in sorted(self._read_in[name], key=lambda w: w or ()):
                        self._dataflow_ref(
                            EdgeKind.RESETS,
                            proc.id,
                            name,
                            node,
                            confidence=CONFIDENCE_HEURISTIC,
                            evidence="name",
                            is_async=False,
                            blocks=None if where is None else list(where),
                        )

    @staticmethod
    def _whole_term(ident: TSNode) -> TSNode:
        """The net *ident* with the selects and members written behind it."""
        whole = ident
        while whole.parent is not None and whole.parent.type in (
            "primary",
            "method_call",
            "subroutine_call",
            "function_subroutine_call",
        ):
            whole = whole.parent
        return whole

    def _other_parts(
        self, node: TSNode, entries: list[dict[str, object]], resets: set[str]
    ) -> set[str]:
        """The nets of *resets*, a part of which (``r_q[0]``) is the reset in the
        event control *entries* of the process *node*, with another part, or the
        whole net, in one of its conditions."""
        parts = {str(e["term"]) for e in entries if e["name"] in resets}
        nets = {str(e["name"]) for e in entries if e["name"] in resets} - parts
        if not nets:
            return set()
        idents: list[TSNode] = []
        self._collect_signal_idents(node, idents, skip=_ASSIGNMENT_TYPES | {"event_control"})
        out: set[str] = set()
        for ident in idents:
            name = self._hier_root(ident)
            if name in nets and net_term(self._text(self._whole_term(ident))) not in parts:
                out.add(name)
        return out

    # -- parts of nets (#661) ---------------------------------------------------

    def _clock_parts(self, src: Node, site: TSNode, terms: Iterable[dict[str, object]]) -> None:
        """Record what part of a net each of the clock *terms* of *src* is, as
        ``attrs["parts"]["c"]``: ``{net: [selects]}`` (``{"ck": ["[0]"]}`` for
        ``posedge ck[0]``, ``""`` for a whole net), with the generate loops around
        *site* (:meth:`_loop_facts`). Nothing where every clock is a whole net that
        no loop declares."""
        found: dict[str, set[str]] = {}
        for net, texts in ((src.attrs.get("parts") or {}).get("c") or {}).items():
            found[net] = set(texts)
        for term in terms:
            name = str(term["name"])
            text = "".join(without_comments(str(term["term"])).split())
            part = text[len(name) :] if text.startswith(name) else ""
            found.setdefault(name, set()).add(part)
        loops = self._loop_facts(
            site, " ".join([*found, *(t for ts in found.values() for t in ts)])
        )
        if not loops and not any(any(texts) for texts in found.values()):
            return
        src.attrs.setdefault("parts", {})["c"] = {n: sorted(t) for n, t in sorted(found.items())}
        if loops:
            src.attrs["loops"] = loops

    def _loop_facts(self, node: TSNode, text: str) -> dict[str, Any] | None:
        """The generate ``for`` loops around *node*, outermost first, when *text*
        names the variable of one or a net that is declared in one, else ``None``:
        ``vars``, ``ranges`` (:func:`_loop_range`), ``exprs`` (:func:`_loop_expr`),
        ``strides`` (:func:`_loop_stride`) if there are any, ``conds``, the ``if``/``case``
        conditions around it that name such a variable (:meth:`_loop_conds`), ``others`` when
        some do not, and ``nets``, how many of the loops each net of *text* is declared in."""
        words = set(_WORD_RE.findall(text))
        names: list[str] = []
        heads: list[str] = []
        blocks: list[tuple[frozenset[str], int]] = []  # its names, the loops inside it
        parent = node.parent
        while parent is not None and parent.type not in _UNIT_DECL_TYPES:
            if parent.type == "generate_block" and not _chain_block(parent):
                blocks.append((self._genblk_scope_of(parent)[1], len(names)))
            elif parent.type == "loop_generate_construct":
                init = self._child(parent, "genvar_initialization")
                ident = self._child(init, *_IDENTIFIER_TYPES) if init is not None else None
                names.append(self._text(ident).strip() if ident is not None else "")
                body = parent.children[-1]
                heads.append(self._text_before(body, parent))
            parent = parent.parent
        if not names:
            return None
        nets: dict[str, int] = {}
        for word in sorted(words - set(names)):
            inside = next((n for declared, n in blocks if word in declared), None)
            if inside is not None and inside < len(names):
                nets[word] = len(names) - inside
        if not nets and words.isdisjoint(names):
            return None
        every = self._loop_conds(node)[1] or []
        conds = [c for c in every if not set(names).isdisjoint(_WORD_RE.findall(c))]
        out: dict[str, Any] = {
            "vars": names[::-1],
            "ranges": [_loop_range(head) for head in heads[::-1]],
            "exprs": [_loop_expr(head) for head in heads[::-1]],
        }
        strides = [_loop_stride(head) for head in heads[::-1]]
        if any(strides):
            out["strides"] = strides
        if conds:
            out["conds"] = conds
        if len(conds) < len(every):
            out["others"] = True
        if nets:
            out["nets"] = nets
        return out

    # -- verification constructs (M5) -------------------------------------------

    def _clocking_event_refs(self, src: Node, subtree: TSNode) -> set[int]:
        """CLOCKED_BY refs for every clocking event under *subtree*.

        Returns the ts-node ids of identifiers inside those events so signal
        collection can skip them (the clock is not an asserted-on signal).
        """
        events: list[TSNode] = []
        self._find_all(subtree, frozenset({"clocking_event"}), events)
        consumed: set[int] = set()
        seen: set[str] = set()
        for event in events:
            idents: list[TSNode] = []
            self._collect_signal_idents(event, idents)
            consumed.update(n.id for n in idents)
            entries = self._event_entries_from_clocking(event)
            self._clock_parts(src, event, [e for e in entries if e["edge"]])
            for entry in entries:
                name = str(entry["name"])
                if entry["edge"] and name not in seen:
                    seen.add(name)
                    self._dataflow_ref(
                        EdgeKind.CLOCKED_BY,
                        src.id,
                        name,
                        event,
                        evidence="sensitivity",
                        edge=entry["edge"],
                    )
        return consumed

    def _event_entries_from_clocking(self, clocking: TSNode) -> list[dict[str, object]]:
        entries: list[dict[str, object]] = []

        def walk(ee: TSNode) -> None:
            subs = self._children(ee, "event_expression")
            if subs:
                for sub in subs:
                    walk(sub)
                return
            edge_node = self._child(ee, "edge_identifier")
            expr = self._child(ee, "expression")
            if expr is None:
                return
            idents: list[TSNode] = []
            self._collect_signal_idents(expr, idents)
            if idents:
                entries.append(
                    {
                        "edge": self._text(edge_node) if edge_node is not None else None,
                        "name": self._hier_root(idents[0]),
                        "term": net_term(self._text(expr)) or self._hier_root(idents[0]),
                    }
                )

        top = self._child(clocking, "event_expression")
        if top is not None:
            walk(top)
        return entries

    def _spec_refs(self, src: Node, subtree: TSNode, kind: EdgeKind) -> None:
        """ASSERTS_ON/COVERS refs for the signal names under *subtree*,
        with its clocking events lifted out as CLOCKED_BY."""
        consumed = self._clocking_event_refs(src, subtree)
        idents: list[TSNode] = []
        self._collect_signal_idents(subtree, idents)
        seen: set[str] = set()
        for ident in idents:
            if ident.id in consumed:
                continue
            name = self._hier_root(ident)
            if name and name not in seen:
                seen.add(name)
                self._dataflow_ref(kind, src.id, name, ident)

    def _on_property_decl(self, node: TSNode) -> None:
        name = self._identifier(node)
        if not name:
            return
        self._count_subtree_errors(node)
        kind = NodeKind.PROPERTY if node.type == "property_declaration" else NodeKind.SEQUENCE
        decl = self._new_node(kind, name, node)
        self._spec_refs(decl, node, EdgeKind.ASSERTS_ON)

    def _on_assertion(self, node: TSNode) -> None:
        if not self._in_dataflow_scope():
            self._visit_children(node)
            return
        self._count_subtree_errors(node)
        statement = next((c for c in node.children if c.type in _ASSERT_STATEMENT_TYPES), None)
        label = self._identifier(node)
        origin = self._origin(node)
        assertion = self._new_node(
            NodeKind.ASSERTION,
            label or f"assert@{origin.line}",
            node,
            statement=_ASSERT_STATEMENT_TYPES[statement.type] if statement is not None else None,
        )
        self._spec_refs(
            assertion, statement if statement is not None else node, EdgeKind.ASSERTS_ON
        )

    def _on_covergroup(self, node: TSNode) -> None:
        origin = self._origin(node)
        self._count_subtree_errors(node)
        name = self._identifier(node) or f"covergroup@{origin.line}"
        group = self._new_node(NodeKind.COVERGROUP, name, node)
        event = self._child(node, "coverage_event")
        if event is not None:
            self._clocking_event_refs(group, event)
        self.scopes.append(_Scope(node_id=group.id, path=group.qualified_name, kind=group.kind))
        try:
            for spec in self._children(node, "coverage_spec_or_option"):
                point = self._child(spec, "cover_point")
                if point is None:
                    continue
                point_origin = self._origin(point)
                point_name = self._identifier(point) or f"cp@{point_origin.line}"
                cp = self._new_node(NodeKind.COVERPOINT, point_name, point)
                expr = self._child(point, "expression")
                if expr is not None:
                    self._spec_refs(cp, expr, EdgeKind.COVERS)
        finally:
            self.scopes.pop()

    def _on_constraint(self, node: TSNode) -> None:
        name = self._identifier(node)
        if name:
            self._new_node(NodeKind.CONSTRAINT, name, node)

    def _on_clocking(self, node: TSNode) -> None:
        """``clocking cb @(posedge clk); input d; output e = v; …``: ``attrs["ports"]`` lists
        its signals as those of a MODPORT are (#721)."""
        ports: list[dict[str, Any]] = []
        for item in self._children(node, "clocking_item"):
            way = self._child(item, "clocking_direction")
            names = self._child(item, "list_of_clocking_decl_assign")
            if way is None or names is None:
                continue
            words = re.findall(r"\b(input|output|inout)\b", self._text(way))
            direction = words[0] if len(set(words)) == 1 else "inout"
            for each in self._children(names, "clocking_decl_assign"):
                port = {"name": self._identifier(each), "direction": direction}
                ports.append(self._view_port(port, self._child(each, "expression")))
        origin = self._origin(node)
        self._count_subtree_errors(node)
        name = self._identifier(node) or f"clocking@{origin.line}"
        block = self._new_node(
            NodeKind.CLOCKING_BLOCK,
            name,
            node,
            is_default=(self._child(node, "default") is not None) or None,
            ports=ports or None,
        )
        if self.scope.kind in _DATAFLOW_SCOPE_KINDS and (edges := self._own_event(node)):
            block.attrs.update(event=[list(edge) for edge in edges], of_unit=True)
        event = self._child(node, "clocking_event")
        if event is not None:
            self._clocking_event_refs(block, event)

    def _on_modport(self, node: TSNode) -> None:
        """``modport m(output a, b, input c)`` -> one MODPORT node per item.

        ``attrs["ports"]`` lists ``{"name", "direction"}`` in declaration order
        (a direction carries over to the following names, as in the LRM), each name
        once: as the compile that reads the modport has it. One that only a branch has
        which that compile skips is ``conditional`` (#541).
        One with an expression, ``.x(q[3:0])``, has the ``nets`` that this names, and
        ``part`` if it is not just a net (#572).
        Clocking and task/function modport entries are not recorded. The
        protocol recogniser (:mod:`hdl_kgraph.graph.protocols`) reads these
        to confirm a port group and to assign per-modport roles.
        """
        for item in self._children(node, "modport_item"):
            name = self._identifier(item)
            if not name:
                continue
            self._new_node(NodeKind.MODPORT, name, item, ports=self._modport_ports(item))

    def _modport_ports(self, item: TSNode) -> list[dict[str, Any]]:
        """The ``ports`` of the ``modport_item`` *item*. A name continues the direction of
        the one before it in the same compile, as an ANSI port does (:meth:`_previous_port`,
        #488): one of a branch that the compile skips is none."""
        held: dict[str, dict[str, Any]] = {}
        read: list[tuple[tuple[BranchTest, ...], str, bool]] = []
        for decl in self._children(item, "modport_ports_declaration"):
            simple = self._child(decl, "modport_simple_ports_declaration")
            if simple is None:
                continue
            way = self._child(simple, "port_direction")
            for port in self._children(simple, "modport_simple_port"):
                here = self._branches(port)
                own, way = way, None
                direction = self._text(own) if own is not None else ""
                for branches, before, stated in reversed(read) if own is None else ():
                    if branches == here or (stated and same_compile(here, branches)):
                        direction = before
                        break
                else:
                    direction = direction or (read[-1][1] if read else "")
                read.append((here, direction, own is not None))
                name = self._identifier(port)
                conditional = not same_compile(self._branches(item), here)
                if not name or (name in held and (conditional or "conditional" not in held[name])):
                    continue
                held.pop(name, None)
                entry: dict[str, Any] = {"name": name, "direction": direction}
                if conditional:
                    entry["conditional"] = True
                held[name] = self._view_port(entry, self._child(port, "expression"))
        return list(held.values())

    def _view_port(self, port: dict[str, Any], expr: TSNode | None) -> dict[str, Any]:
        """*port* of a modport or clocking block, with what the *expr* behind it names."""
        if expr is not None:
            idents: list[TSNode] = []
            self._collect_signal_idents(expr, idents)
            port["nets"] = sorted({self._hier_root(i) for i in idents})
            if not self._bare_name(expr):
                port["part"] = True
        return port

    _DISPATCH = {
        "module_declaration": _on_design_unit,
        "interface_declaration": _on_design_unit,
        "program_declaration": _on_design_unit,
        "package_declaration": _on_package,
        "class_declaration": _on_class,
        "ansi_port_declaration": _on_ansi_port,
        "port": _on_nonansi_port,
        "port_declaration": _on_port_declaration,
        "parameter_port_list": _on_parameter_port_list,
        "parameter_declaration": _on_parameter_declaration,
        "local_parameter_declaration": _on_parameter_declaration,
        "type_parameter_declaration": _on_type_parameters,
        "type_declaration": _on_type_declaration,
        "function_declaration": _on_function,
        "task_declaration": _on_task,
        "class_constructor_declaration": _on_constructor,
        "dpi_import_export": _on_dpi,
        "module_instantiation": _on_instantiation,
        "interface_instantiation": _on_interface_instantiation,
        # As a primitive's first terminal is an lvalue, the grammar takes an
        # instance of a module that starts with a bit select for one (#569). The
        # link tells which it is: either may be declared in another file (#629).
        "udp_instantiation": _on_instantiation,
        "bind_directive": _on_bind,
        "udp_declaration": _on_primitive,
        "package_import_declaration": _on_import,
        "package_export_declaration": _on_export,
        "parameter_override": _on_defparam,
        # M5: dataflow + clocks
        "net_declaration": _on_net_declaration,
        "data_declaration": _on_data_declaration,
        "continuous_assign": _on_continuous_assign,
        "gate_instantiation": _on_gate,
        "always_construct": _on_always,
        # M5: verification constructs
        "property_declaration": _on_property_decl,
        "sequence_declaration": _on_property_decl,
        "concurrent_assertion_item": _on_assertion,
        "covergroup_declaration": _on_covergroup,
        "constraint_declaration": _on_constraint,
        "clocking_declaration": _on_clocking,
        "modport_declaration": _on_modport,
    }


#: Validate the grammar's node-type surface once (the names the walker
#: dispatches on); a rename upstream would otherwise silently under-extract.
_grammar_validated = False


def _validate_sv_grammar() -> None:
    global _grammar_validated
    if _grammar_validated:
        return
    validate_grammar(
        SV_LANGUAGE,
        set(_Walker._DISPATCH)
        | set(_HEADER_TYPES)
        | set(_IDENTIFIER_TYPES)
        | set(_PORT_NAME_LISTS)
        | _UNIT_ITEM_TYPES
        | {"conditional_generate_construct", "net_lvalue"},
        grammar="tree-sitter-systemverilog grammar",
    )
    _grammar_validated = True


class SystemVerilogParser:
    """Tree-sitter based SystemVerilog/Verilog pass-1 parser."""

    suffixes = SUFFIXES

    def __init__(self) -> None:
        _validate_sv_grammar()
        self._parser = TSParser(SV_LANGUAGE)

    def parse(
        self,
        path: Path,
        text: str,
        line_map: Sequence[LineOrigin] | None = None,
        extern_tasks: Mapping[str, str | Sequence[PackageTask]] | None = None,
    ) -> FileIR:
        """Parse one file into its per-file IR.

        *extern_tasks* maps ``pkg.task`` to the ``inline_source`` of a
        package task declared in another file (#284), or to one per `` `ifdef ``
        branch that declares it (#575), for the calls a clocked process may
        inline.

        *path* should be relative to the build root; it becomes the node-id
        prefix and ``Node.file`` for everything in the file. When *text* is
        preprocessor output, pass its *line_map* so spans and file
        attribution track the original sources (including spliced headers).
        """
        relpath = path.as_posix()
        language = (
            Language.SYSTEMVERILOG if path.suffix in SYSTEMVERILOG_SUFFIXES else Language.VERILOG
        )
        ir = FileIR(path=relpath)
        file_node = Node(
            id=file_node_id(relpath),
            kind=NodeKind.FILE,
            name=path.name,
            qualified_name=relpath,
            file=relpath,
            language=language,
        )
        ir.nodes.append(file_node)
        # Work around tree-sitter grammar gaps (e.g. function-call size casts)
        # before parsing; line-count-preserving, so *line_map* stays valid.
        # Comments may stand between any two tokens, where the walker expects none (#588).
        text = blank_open_attributes(blank_comments(text))
        source = normalize_sv_source(text).encode()
        rows: Sequence[int] | None = None
        try:
            source, tree = _parsed(self._parser, source)
            if line_map is not None:
                source, tree = _separate_branches(self._parser, text, line_map, source, tree)
                if tree.root_node.has_error:
                    split = split_statements(text, line_map, self._parses)
                    if split is not None:
                        parsed = _separate_branches(
                            self._parser, split.text, split.line_map, *self._read(split.text)
                        )
                        if _count_errors(parsed[1].root_node) < _count_errors(tree.root_node):
                            (source, tree), (text, line_map, rows) = parsed, split
            walker = _Walker(ir, relpath, language, source, line_map, extern_tasks, text)
            walker.scopes.append(_Scope(node_id=file_node.id, path=""))
            walker.note_repeated(tree.root_node)
            walker.visit(tree.root_node)
            walker.record_file_members(tree.root_node)
            # #170: recognise protocol port groups from the unit's own ports.
            protocols.annotate_ir(ir)
            if line_map is not None:
                cut_statements.mark(ir.nodes, text, line_map)
            dropped = dropped_statements.warning(
                ir, _outer_errors(tree.root_node, source), walker._origin_at
            )
            if dropped:
                ir.warnings.append(dropped)
            if line_map is not None:
                clock_macros.mark(
                    ir,
                    text,
                    line_map,
                    lambda other, origins: self.parse(path, other, origins, extern_tasks),
                )
        except Exception as exc:  # defensive: a walker bug must not abort the build
            ir.record_parse_error(f"{relpath}: internal parser error ({exc})")
        if rows is not None:  # the caller knows the lines of its own text
            ir.error_rows = [(min(own), max(own)) for own in _rows_of(ir.error_rows, rows)]
        return ir

    def _read(self, text: str) -> tuple[bytes, TSTree]:
        return _parsed(self._parser, normalize_sv_source(blank_open_attributes(text)).encode())

    def _parses(self, text: str, kind: Kind) -> bool:
        """Whether *text* parses as code of the *kind* (:mod:`.branch_statements`)."""
        return not self._read(_WITHIN[kind].format(text))[1].root_node.has_error


#: Code around a statement of each kind.
_WITHIN: dict[Kind, str] = {
    "item": "module m;{}\nendmodule",
    "statement": "module m; initial begin{}\nend endmodule",
    # Not at the end of a process: a `case` behind the statement would be an item.
    "only": "module m; initial do{}\nwhile (1); endmodule",
    "case item": "module m; case (1){}\nendcase endmodule",
    "case statement": "module m; initial case (1){}\nendcase endmodule",
    "connection": "module m; m m({}\n); endmodule",
}


def _rows_of(found: Sequence[tuple[int, int]], rows: Sequence[int]) -> Iterator[list[int]]:
    """The *rows* that each range of lines in *found* stands for."""
    return (list(rows[first : last + 1] or rows[-1:]) for first, last in found)


def _decoded(text: bytes) -> str:
    """The *text* of a node, without what :mod:`.member_lists` put in."""
    found = text.decode(errors="replace")
    return member_lists.unmarked(found) if "\v" in found else found


def _parsed(parser: TSParser, source: bytes) -> tuple[bytes, TSTree]:
    """The tree of *source*, and the text that was parsed for it: *source* with what valid
    code needs to get around faults of the grammar. A text without an error stays as it is."""
    source, tree = _fill_leading_blanks(parser, source, parser.parse(source))
    while tree.root_node.has_error:
        better = _with_members(parser, source, tree)
        if better is None:
            break
        source, tree = _fill_leading_blanks(parser, *better)
    return source, tree


#: How often :func:`_with_members` parses a text again for one step.
_MAX_TRIES = 20


def _with_members(parser: TSParser, source: bytes, tree: TSTree) -> tuple[bytes, TSTree] | None:
    """*source* with the parentheses of :mod:`.member_lists`, and its tree, if that has fewer
    errors than *tree* and each of them is where one was (#757). Tried for the lists at all
    errors, for all lists, as an error can hide the next one, and for those at each error, as
    another one may be a real one."""
    lists = member_lists.member_lists(source)
    if not lists:
        return None
    errors = _error_extents(tree.root_node)
    tried = {source}
    for some in (errors, [(0, len(source))], *([error] for error in sorted(errors))):
        changed, added = member_lists.bracketed(source, lists, some)
        if changed in tried:
            continue
        if len(tried) > _MAX_TRIES:
            break
        tried.add(changed)
        new = parser.parse(changed)
        left = _error_extents(new.root_node)
        starts = [start - bisect_left(added, start) for start, _end in left]
        if len(left) < len(errors) and all(
            any(first <= start <= last for first, last in errors) for start in starts
        ):
            return changed, new
    return None


def _fill_leading_blanks(parser: TSParser, source: bytes, tree: TSTree) -> tuple[bytes, TSTree]:
    """*source*, whose tree is *tree*, parsed with :data:`_OPEN_CONNECTION` in the leading
    blank of each positional connection list (``cap u(, clk, d)``, #508). Returns the text
    parsed as well.

    The grammar has no rule for a list that starts with a blank. How it recovers
    depends on what follows: a one-letter name or a digit is lost as a symbol of
    a UDP table, and a call ``f(a)`` can end the instance. With a name in the
    blank the list parses, and the code, which is valid, counts no parse error.
    The name is inserted within its line, so the line map holds, and holds no
    comma, so :func:`original_column` tells it from the text.
    """
    # An insertion can uncover a list that the error before it had swallowed.
    while tree.root_node.has_error:
        blanks = [
            match.end() - 1
            for match in _LEADING_BLANK_RE.finditer(source)
            if _opens_connections(tree.root_node, match.start())
        ]
        if not blanks:
            break
        ends = [*blanks, len(source)]
        parts = [source[a:b] for a, b in zip([0, *blanks], ends, strict=True)]
        source = _OPEN_CONNECTION.encode().join(parts)
        tree = parser.parse(source)
    return source, tree


def _separate_branches(
    parser: TSParser, text: str, line_map: Sequence[LineOrigin], source: bytes, tree: TSTree
) -> tuple[bytes, TSTree]:
    """*source* and its *tree*, or those of *text* with the connections and the ports of
    different `` `ifdef `` branches separated (:func:`separate_branches`, #579, #735) if
    that has fewer syntax errors. Two branches may also make one valid entry (``q`` and
    ``.c(ck)`` a call), so what surely is two needs no error. The line map holds, and what
    is added is not in *text*, so :func:`original_column` tells it from it."""
    if not any(o.branches or o.columns for o in line_map):
        return source, tree

    def branches(place: tuple[int, int]) -> tuple[BranchTest, ...]:
        line, column = place
        return line_map[line].branches_at(column) if line < len(line_map) else ()

    def exclusive(one: tuple[int, int], other: tuple[int, int]) -> bool:
        return not same_compile(branches(one), branches(other))

    errors = _count_errors(tree.root_node)
    tried = text
    for strict in (False, True) if errors else (True,):
        separated = separate_branches(text, exclusive, strict=strict)
        if separated in (text, tried):
            continue
        tried = separated
        parsed = _parsed(parser, normalize_sv_source(blank_open_attributes(separated)).encode())
        found = _count_errors(parsed[1].root_node)
        if found < errors or (strict and found == errors):
            return parsed
    return source, tree


def _count_errors(root: TSNode) -> int:
    return len(_error_extents(root))


def _error_extents(root: TSNode) -> list[tuple[int, int]]:
    """The first byte, and the one behind the last, of each syntax error."""
    found, pending = [], [root]
    while pending:
        node = pending.pop()
        if node.has_error:
            if node.is_error or node.is_missing:
                found.append((node.start_byte, node.end_byte))
            pending.extend(node.children)
    return found


#: What :mod:`.dropped_statements` looks at around a syntax error.
_ITEM_TYPES = frozenset(
    {
        "always_construct",
        "continuous_assign",
        "module_instantiation",
        "initial_construct",
        "net_declaration",
        "data_declaration",
    }
)


def _outer_errors(root: TSNode, source: bytes) -> list[SyntaxErrorAt]:
    """The syntax errors that are not in another one, in the order of the text."""

    def read(node: TSNode) -> tuple[int, str]:
        return node.start_point[0], _decoded(source[node.start_byte : node.end_byte])

    found: list[SyntaxErrorAt] = []
    pending: list[tuple[TSNode, TSNode | None]] = [(root, None)]
    while pending:
        node, item = pending.pop()
        if node.is_error or node.is_missing:
            found.append(SyntaxErrorAt(*read(node), *read(item or node)))
        elif node.has_error:
            item = node if node.type in _ITEM_TYPES else item
            pending.extend((child, item) for child in reversed(node.children))
    return found


def _opens_connections(root: TSNode, paren: int) -> bool:
    """Whether the ``(`` at byte *paren* opens an instance's connection list."""
    node = root.descendant_for_byte_range(paren, paren + 1)
    return (
        node is not None
        and node.type == "("
        and node.parent is not None
        and node.parent.type in _INSTANCE_TYPES
        and any(child.type == "name_of_instance" for child in node.parent.children)
    )


_EXTERN_PARSER: TSParser | None = None


def _extern_parser() -> TSParser:
    """The parser for package tasks of other files (#284) and lone expressions."""
    global _EXTERN_PARSER
    if _EXTERN_PARSER is None:
        _EXTERN_PARSER = TSParser(SV_LANGUAGE)
    return _EXTERN_PARSER


def _ways(here: Branches, tests: Iterable[Branches]) -> list[Branches]:
    """The compiles of the conditions *tests* names beside those of the branches
    *here* (#575): first the one that defines no more, then those that differ from
    it, the ones with the fewest differences first."""
    alternatives = [[t for t in branches if t.condition] for branches in tests]
    known = {test.condition for test in here}
    free = {t.condition: t for branches in alternatives for t in branches}
    free = {name: test for name, test in sorted(free.items()) if name not in known}
    if len(free) <= _MAX_CALL_CONDITIONS:
        ways = [
            tuple(t._replace(holds=h) for t, h in zip(free.values(), held, strict=True))
            for held in product((False, True), repeat=len(free))
        ]
    else:
        ways = [(t._replace(holds=not t.default),) for t in free.values()]
        ways += [tuple(t for t in branches if t.condition in free) for branches in alternatives]
    ways.sort(key=lambda way: sum(t.holds != t.default for t in way))
    return [(), *(way for way in ways if way)]


def _merge_blocking(states: list[_BlockingState]) -> _BlockingState:
    """Where control flow joins (#261): every value any path brings, and the
    register's own value wherever some path assigned nothing."""
    out: _BlockingState = {}
    for name in sorted({n for st in states for n in st}):
        defs: frozenset[_BlockingDef] = frozenset()
        old = False
        for st in states:
            entry = st.get(name)
            if entry is None:
                old = True
            else:
                defs |= entry[0]
                old = old or entry[1]
        out[name] = (defs, old)
    return out


def _with_values(text: str, values: Mapping[str, str]) -> str:
    """*text* with each name of *values* replaced by its value."""

    def value(match: re.Match[str]) -> str:
        found = values.get(match[0])
        lo, hi = match.span()
        if found is None or text[lo - 1 : lo] == ".":
            return match[0]
        alone = text[lo - 1 : lo] + text[hi : hi + 1] in ("[]", "()", "")
        return found if alone else f"({found})"

    return _WORD_RE.sub(value, text) if values else text


def _either(one: _Source, other: _Source) -> _Source:
    """What is given the value of *one* or of *other*, or a part of each."""
    parts, index = _merged(one[1], other[1]), one[2] | other[2]
    if one[0] in _MOVES and other[0] in _MOVES:
        return max(one[0], other[0], key=_MOVES.index), parts, index
    for each, rest in ((one, other), (other, one)):
        if rest[0] == "copy" and not rest[1]:  # constants
            return each[0], parts, index
    return "logic", parts, index


def _one_less(index: str) -> str:
    """The index below *index*: ``6`` for ``7``, ``W-2`` for ``W-1``."""
    if index.isdecimal():
        return str(int(index) - 1)
    found = re.fullmatch(r"(\w+)(?:-(\d+))?", index)
    return f"{found[1]}-{int(found[2] or 0) + 1}" if found else ""


def _chained(op: str, by: Iterable[str]) -> str:
    """The ``op`` of a value that *op* makes of what each of *by* has moved."""
    inner = list(by)
    if op not in _MOVES:
        return op  # ``b ^ (b >> 1)`` is a gray code, whatever ``b`` is
    if all(each in _MOVES for each in inner):
        return max([op, *inner], key=_MOVES.index)
    return "gray" if op == "copy" and inner == ["gray"] else "logic"


def _merged(one: _Parts, other: Mapping[str, set[str]]) -> _Parts:
    out = {name: set(parts) for name, parts in one.items()}
    for name, parts in other.items():
        out.setdefault(name, set()).update(parts)
    return out


def _without_variables(
    facts: set[_Fact], names: Collection[str], written: set[_Fact]
) -> tuple[set[_Fact], set[str]]:
    """The *facts* of the nets of a clocked process, without those of its variables *names*,
    and what only goes into such a variable. Where a value may be one of an earlier edge, it is
    logic of all that the variable is given. *written*: the facts of the assignments alone."""
    given: dict[str, set[str]] = {name: set() for name in names}
    for lhs, _op, data, index in facts:
        if lhs in given:
            given[lhs].update(data, index)
    changed = True
    while changed:
        changed = False
        for held in given.values():
            more = {source for name in held & given.keys() for source in given[name]} - held
            changed = changed or bool(more)
            held |= more
    out: set[_Fact] = set()
    for lhs, op, data, index in facts:
        if lhs in given:
            continue
        taken = {*data, *index}
        if through := taken & given.keys():
            for name in through:
                taken |= given[name]
            out.add((lhs, "logic", tuple(sorted(taken - given.keys())), ()))
        elif lhs in data and (lhs, op, data, index) not in written:
            # Its own value, through a variable: it may hold it or shift it.
            out.add((lhs, "logic", data, index))
        else:
            out.add((lhs, op, data, index))
    used = {name for _lhs, _op, data, index in out for name in (*data, *index)}
    return out, {name for held in given.values() for name in held} - given.keys() - used


def _through(names: Iterable[str], made: Mapping[str, _Source]) -> _Parts:
    """*names*, with what the variables of the process among them are *made* of."""
    parts: _Parts = {}
    for name in names:
        parts = _merged(parts, made[name][1] if name in made else {name: {""}})
    return parts


def _resolve_blocking(
    op: str, data: tuple[str, ...], index: tuple[str, ...], state: _BlockingState
) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    """An assignment's ``(op, data, index)`` with each name a blocking
    assignment may have set replaced by that assignment's roots (#261); the
    name itself stays where the register's value may still reach."""
    out_data: set[str] = set()
    out_index: set[str] = set()
    for name in data:
        defs, old = state.get(name, (frozenset(), True))
        if old:
            out_data.add(name)
        for d_op, d_data, d_index in sorted(defs):
            out_data.update(d_data)
            out_index.update(d_index)
            if d_op == "copy":
                continue
            if op in _MOVES and d_op in _MOVES:
                op = max(op, d_op, key=_MOVES.index)
                continue
            # ``g = b ^ (b >> 1); q <= g;`` loads ``q`` from a gray conversion.
            op = "gray" if op == "copy" and d_op == "gray" and len(data) == 1 else "logic"
    for name in index:
        defs, old = state.get(name, (frozenset(), True))
        if old:
            out_index.add(name)
        for _d_op, d_data, d_index in defs:
            out_index.update(d_data)
            out_index.update(d_index)
    return op, tuple(sorted(out_data)), tuple(sorted(out_index))
