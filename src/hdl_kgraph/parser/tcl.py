"""Tcl parser backends (M10) — SDC/XDC timing, UPF power intent, flow scripts.

SDC, XDC, UPF, and tool-flow ``.tcl`` are constrained Tcl subsets, so every
backend here shares one command tokenizer (and the SDC/UPF backends share the
:class:`_TclConstraintParser` node/ref scaffolding). Tcl is never *evaluated* —
only literal ``set NAME value`` substitution is attempted (see ROADMAP.md
"Risks"), plus, for SDC/XDC only, simple ``foreach`` / ``if`` over literals
and lists (:class:`_SdcScript`, #264), and ``{*}`` / ``[list ...]``
arguments (#270); a constraint inside any other control flow, or with an
argument not evaluated, is warned about, never guessed. Unknown commands and malformed input
are tolerated, never fatal.

* **SDC/XDC** (:class:`SdcParser`): ``create_clock``/``create_generated_clock``
  -> CLOCK nodes; ``set_false_path``/``set_multicycle_path``/``set_input_delay``/
  ``set_output_delay``/``set_clock_groups``/``set_case_analysis`` ->
  TIMING_CONSTRAINT nodes with CONSTRAINS edges (``get_*`` object queries
  resolved in pass 2: exact 1.0, glob 0.8/0.6). ``create_clock`` is
  authoritative clock evidence — it upgrades M5's 0.4 CLOCKED_BY heuristic to
  1.0 (see
  :func:`hdl_kgraph.graph.clocks.apply_sdc_clock_evidence`), and
  ``set_clock_groups -asynchronous`` / ``set_false_path`` feed the CDC report as
  declared-safe crossings (see :func:`hdl_kgraph.graph.clocks.cdc_suspects`).
  ``set_case_analysis 0|1`` ties a quasi-static net (#222): the CDC bridge
  hands no domain on through it (see
  :func:`hdl_kgraph.graph.clocks.case_analysis_targets`).
* **UPF** (:class:`UpfParser`): ``create_power_domain`` -> POWER_DOMAIN nodes;
  ``-elements`` -> CONSTRAINS edges; isolation/retention/level-shifter
  strategies folded into the domain's attrs.
* **Flow scripts** (:class:`TclScriptParser`): ``read_*``/``analyze``/
  ``add_files``/``source`` -> REFERENCES_FILE edges to the file each names,
  resolved by path in pass 2 (real FILE node, else an unresolved stub).
"""

from __future__ import annotations

import itertools
import posixpath
import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

from hdl_kgraph.ids import decl_node_id, file_node_id, unique_node_id
from hdl_kgraph.parser.base import FileIR, UnresolvedRef
from hdl_kgraph.schema import Edge, EdgeKind, Language, Node, NodeKind

SDC_SUFFIXES = frozenset({".sdc", ".xdc"})
UPF_SUFFIXES = frozenset({".upf"})
SCRIPT_SUFFIXES = frozenset({".tcl"})

#: ``get_*`` object-query commands → the query kind recorded on the CONSTRAINS
#: ref (pass-2 resolution maps each kind to the design NodeKind it targets).
_GET_QUERY = {
    "get_ports": "ports",
    "get_pins": "pins",
    "get_nets": "nets",
    "get_cells": "cells",
    "get_clocks": "clocks",
    "all_clocks": "clocks",
}

#: ``set_*`` timing-exception/delay commands → TIMING_CONSTRAINT.
_CONSTRAINT_COMMANDS = frozenset(
    {
        "set_false_path",
        "set_multicycle_path",
        "set_input_delay",
        "set_output_delay",
        "set_clock_groups",
        "set_max_delay",
        "set_min_delay",
        "set_case_analysis",
    }
)

_VAR_RE = re.compile(r"\$\{(\w+)\}|\$(\w+)")

#: ``create_clock`` / ``create_generated_clock`` options that take a value: a
#: braced or bracketed one (``-source [get_ports clk]``, ``-waveform {0 5}``)
#: is never the clock's own object query.
_CLOCK_VALUE_OPTIONS = frozenset(
    {
        "-name",
        "-period",
        "-waveform",
        "-source",
        "-master_clock",
        "-divide_by",
        "-multiply_by",
        "-duty_cycle",
        "-edges",
        "-edge_shift",
    }
)
#: Those that take none.
_CLOCK_FLAGS = frozenset({"-add", "-combinational", "-invert"})

#: ``create_generated_clock`` options that change the waveform beyond a
#: ratio (#250): such a clock is never read as its source's own clock.
_GENERATED_WAVEFORM_OPTIONS = ("-invert", "-edges", "-edge_shift", "-duty_cycle")

#: ``set_clock_groups`` flags declaring the groups exclusive (#238).
_EXCLUSIVE_FLAGS = ("-logically_exclusive", "-physically_exclusive", "-exclusive")


def is_glob(pattern: str) -> bool:
    """True if *pattern* contains a glob metacharacter (SDC uses shell globs)."""
    return any(ch in pattern for ch in "*?[")


def _split_words(text: str) -> list[str]:
    """Split one Tcl command into words, honoring ``{}`` / ``[]`` / ``"..."``.

    Grouping is preserved verbatim (e.g. ``[get_pins u/c[0]]`` stays one word,
    nested ``[0]`` included); the object-query parser unwraps it afterwards.
    """
    return [word for _start, word in _word_spans(text)]


def _word_spans(text: str) -> list[tuple[int, str]]:
    """:func:`_split_words` with the offset in *text* each word starts at."""
    words: list[tuple[int, str]] = []
    buf: list[str] = []
    start = 0
    brace = brack = 0
    in_quote = False
    for pos, ch in enumerate(text):
        if not buf:
            start = pos
        if in_quote:
            buf.append(ch)
            if ch == '"':
                in_quote = False
            continue
        if ch == '"':
            in_quote = True
            buf.append(ch)
        elif ch == "{":
            brace += 1
            buf.append(ch)
        elif ch == "}":
            brace = max(0, brace - 1)
            buf.append(ch)
        elif ch == "[":
            brack += 1
            buf.append(ch)
        elif ch == "]":
            brack = max(0, brack - 1)
            buf.append(ch)
        elif ch.isspace() and brace == 0 and brack == 0:
            if buf:
                words.append((start, "".join(buf)))
                buf = []
        else:
            buf.append(ch)
    if buf:
        words.append((start, "".join(buf)))
    return words


def _iter_commands(text: str) -> Iterator[tuple[int, list[str]]]:
    """Yield ``(line_number, words)`` for each Tcl command.

    Backslash-newline continuations are joined; ``#`` at command position
    starts a comment (Tcl semantics — an inline ``#`` is not a comment); ``;``
    separates commands on one physical line.
    """
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        start = i + 1  # 1-indexed line of the command
        raw = lines[i]
        while raw.endswith("\\") and i + 1 < len(lines):
            raw = raw[:-1] + " " + lines[i + 1]
            i += 1
        i += 1
        for piece in raw.split(";"):
            stripped = piece.strip()
            if not stripped or stripped.startswith("#"):
                continue
            words = _split_words(stripped)
            if words:
                yield start, words


def _substitute(words: list[str], variables: dict[str, str]) -> list[str]:
    """Literal ``$VAR`` / ``${VAR}`` substitution; unknown vars are left as-is."""
    if not variables:
        return words

    def repl(match: re.Match[str]) -> str:
        """Resolve one ``$VAR``/``${VAR}`` match, leaving unknown names verbatim."""
        name = match.group(1) or match.group(2)
        return variables.get(name, match.group(0))

    return [_VAR_RE.sub(repl, w) for w in words]


#: The object queries whose objects a clock can be on: those that name a net.
_NET_QUERIES = frozenset({"ports", "pins", "nets"})


def _object_patterns(word: str, default_kind: str) -> list[tuple[str, str]]:
    """Parse one object-query word into ``(query_kind, pattern)`` pairs.

    Handles ``[get_ports clk]``, ``[get_ports {a b}]``, ``[get_ports value*]``,
    a bare brace list ``{sys_clk div_clk}`` (clock names in ``-group``), and a
    bare name. An unrecognized ``[expr ...]`` yields nothing.
    """
    word = word.strip()
    if word.startswith("[") and word.endswith("]"):
        inner = _split_words(word[1:-1].strip())
        if not inner:
            return []
        kind = _GET_QUERY.get(inner[0])
        args = _query_args(inner[0], inner[1:])
        if kind is None or args is None:
            return []
        out: list[tuple[str, str]] = []
        for arg in args:
            for pat in _clock_names(arg) if kind == "clocks" else _unbrace(arg):
                out.append((kind, pat))
        return out
    if default_kind == "clocks" and not ("[get_" in word and word.startswith("{")):
        return [(default_kind, name) for name in _clock_names(word)]
    if word.startswith("{") and word.endswith("}"):
        if "[" not in word:
            return [(default_kind, name) for name in _unbrace(word)]
        # A list whose elements may be object queries (``{*}`` / ``[list
        # [get_clocks a] b]`` evaluated, #270).
        pairs: list[tuple[str, str]] = []
        for element in _split_words(word[1:-1]):
            if _is_query(element):
                pairs.extend(_object_patterns(element, default_kind))
            elif default_kind == "clocks":
                pairs.append((default_kind, _clock_name(element, escaped=True)))
            else:
                pairs.extend((default_kind, name) for name in _unbrace(element))
        return pairs
    if word:
        return [(default_kind, word)]
    return []


#: ``get_*`` query flags that take no value and that the analysis may drop
#: (#309): ``-quiet`` / ``-verbose`` only change the messages a tool prints;
#: ``-hierarchical`` (Vivado's ``-hier``) searches every level, as pass 2
#: already matches a path from the leaf up; it is recorded, as a name without a
#: path is one of the top level without it (:func:`_hierarchical_objects`, #521,
#: #582); ``-nocase`` can only add
#: objects whose names differ from the pattern by letter case, so reading
#: the pattern case-sensitively reads a subset of them. Vivado's
#: ``get_clocks -include_generated_clocks`` adds the clocks generated from
#: the named ones: the named clocks are the query's objects, and the
#: patterns that carry the flag are recorded (:func:`_generated_patterns`,
#: #311) so the analysis adds the clocks generated from them. A unique
#: prefix of one of them (``-include``, ``-q``) is that flag
#: (:func:`_canonical_flag`, #326).
_QUERY_FLAGS = frozenset(
    {"-quiet", "-verbose", "-hierarchical", "-hier", "-nocase", "-include_generated_clocks"}
)

#: Those that search every level (Vivado's ``-hier`` is Synopsys's
#: ``-hierarchical``).
_HIERARCHICAL = frozenset({"-hierarchical", "-hier"})

_COMMON_QUERY_OPTIONS = frozenset(
    {
        "-quiet",
        "-verbose",
        "-regexp",
        "-nocase",
        "-exact",
        "-filter",
        "-of_objects",
        "-match_style",
    }
)
_HIER_QUERY_OPTIONS = _COMMON_QUERY_OPTIONS | {"-hierarchical", "-hsc"}

#: Every option of each ``get_*`` query, as Vivado, Synopsys DC/PrimeTime
#: and OpenSTA document it (#326), modelled (:data:`_QUERY_FLAGS`) or not.
#: These tools take any unique prefix of an option (``-include`` for
#: ``-include_generated_clocks``), so a prefix is judged against all of a
#: query's options: one that two of them share (``get_nets -h``:
#: ``-hierarchical`` or ``-hsc``) names neither (:func:`_canonical_flag`).
_QUERY_OPTIONS: dict[str, frozenset[str]] = {
    "get_ports": _COMMON_QUERY_OPTIONS | {"-scoped_to_current_instance", "-prop_thru_buffers"},
    "get_pins": _HIER_QUERY_OPTIONS | {"-leaf", "-include_replicated_objects"},
    "get_nets": _HIER_QUERY_OPTIONS
    | {"-top_net_of_hierarchical_group", "-segments", "-boundary_type"},
    "get_cells": _HIER_QUERY_OPTIONS | {"-include_replicated_objects"},
    "get_clocks": _COMMON_QUERY_OPTIONS | {"-include_generated_clocks"},
}


def _canonical_flag(query: str, word: str) -> str:
    """The option of the *query* command (``get_clocks``...) that the flag
    *word* names (#326): itself when it is one, else the one option of
    :data:`_QUERY_OPTIONS` it is a prefix of (``-include`` →
    ``-include_generated_clocks``). *word* unchanged when it is the prefix
    of no option or of several (ambiguous: the tools reject it)."""
    options = _QUERY_OPTIONS.get(query, frozenset())
    if word in options or len(word) < 2:
        return word
    matches = [option for option in options if option.startswith(word)]
    return matches[0] if len(matches) == 1 else word


def _query_args(query: str, args: list[str]) -> list[str] | None:
    """The object patterns of a ``get_*`` *query*'s argument words, without
    the flags of :data:`_QUERY_FLAGS` (#309), or a unique prefix of one
    (#326); ``None`` when another flag (``-filter``, ``-regexp``,
    ``-of_objects``, an ambiguous prefix...) changes what matches in a way
    not modelled: the query is then not known."""
    out: list[str] = []
    for arg in args:
        if arg.startswith("-"):
            if _canonical_flag(query, arg) in _QUERY_FLAGS:
                continue
            return None
        out.append(arg)
    return out


def _query_flags(word: str) -> set[str]:
    """The flags of :func:`_query_args` not modelled in the ``get_*``
    queries of an object word (#309), a brace list's elements included,
    as written (an ambiguous prefix stays a prefix, #326)."""
    word = word.strip()
    if _is_query(word):
        inner = _split_words(word[1:-1])
        return {
            a
            for a in inner[1:]
            if a.startswith("-") and _canonical_flag(inner[0], a) not in _QUERY_FLAGS
        }
    if word.startswith("{") and word.endswith("}") and "[" in word:
        return {f for element in _split_words(word[1:-1]) for f in _query_flags(element)}
    return set()


def _without_quiet(words: list[str]) -> list[str]:
    """The words of an object query (its command first) without its
    ``-quiet`` flag, abbreviated or not (#326)."""
    return words[:1] + [w for w in words[1:] if _canonical_flag(words[0], w) != "-quiet"]


def _unknown_query_flags(words: list[str]) -> set[str]:
    """The flags not modelled (:func:`_query_flags`) in the object queries
    of an SDC fact command (#309): when there are any, the command is not
    read at all. ``-clock``'s value is kept verbatim, never resolved, so it
    is not looked at."""
    clock_values = {i + 1 for i, w in enumerate(words) if w == "-clock"}
    return {
        flag
        for i, word in enumerate(words)
        if i and i not in clock_values
        for flag in _query_flags(word)
    }


def _unread_query(word: str) -> str:
    """The command of an object word that names no object here (#609): a query that
    is not modelled (``[get_registers a_q]``, ``[all_inputs]``, a proc) or one
    without a name (``[get_ports {}]``); the word itself for an empty list. ``""``
    for a word that names some object. Such a word must not read as an option that
    is not there: without its ``-from``, a false path covers more."""
    word = word.strip()
    if not word.startswith(("[", "{")) or _object_patterns(word, "ports"):
        return ""
    head = _split_words(word[1:-1])[:1] if word.startswith("[") else []
    return head[0] if head else word


def _every_clock(word: str) -> bool:
    """True for ``[all_clocks]``, and for ``[get_clocks]`` without a name."""
    if not _is_query(word):
        return False
    head, *args = _split_words(word[1:-1])
    return head in ("all_clocks", "get_clocks") and _query_args(head, args) == []


def _unread_objects(words: list[str]) -> set[str]:
    """The queries of an SDC command that name no object here
    (:func:`_unread_query`, #609) and without which it must not be read: it would
    cover more than it says, or nothing.

    ``-from [all_clocks]`` (or ``-to``) next to another option says what the
    command says without it, so it is none. A ``set_clock_groups`` keeps the pairs
    of its other groups, if two are left. The ``-source`` and ``-master_clock`` of
    a generated clock are :func:`_without_unread_source`'s. The delay and multicycle
    commands constrain no crossing either way."""
    head = words[0]
    if head in ("create_clock", "create_generated_clock"):
        # An empty list is no object, as in a virtual clock.
        return {_unread_query(_clock_target(words))} - {"", "{}"}
    if head == "set_clock_groups":
        groups = [_unread_query(words[i + 1]) for i, w in enumerate(words[:-1]) if w == "-group"]
        return set() if groups.count("") >= 2 else set(groups) - {""}
    if head not in ("set_false_path", "set_case_analysis"):
        return set()
    options = {
        i: words[i - 1] for i, w in enumerate(words) if i and words[i - 1] in _OBJECT_OPTIONS
    }
    first = 2 if head == "set_case_analysis" else 1  # behind the value it ties to
    objects = [
        i
        for i, w in enumerate(words)
        if i in options or (i >= first and w.startswith("[") and words[i - 1] != "-comment")
    ]
    unread = {i: query for i in objects if (query := _unread_query(words[i]))}
    if len(unread) < len(objects):
        for i in set(unread) & set(options):
            role, _edge = _ENDPOINT_OPTIONS.get(options[i], ("", ""))
            if role in ("from", "to") and _every_clock(words[i]):
                del unread[i]
    return set(unread.values())


def _without_unread_source(words: list[str]) -> tuple[list[str], set[str]]:
    """The words of a ``create_generated_clock`` without its ``-source`` and
    ``-master_clock`` when one of them names no object here (#609), and the
    queries that do not: the clock is there, its master is not known."""
    at = [
        i
        for i, w in enumerate(words[:-1])
        if words[0] == "create_generated_clock" and w in ("-source", "-master_clock")
    ]
    unread = {q for i in at if (q := _unread_query(words[i + 1]))}
    if not unread:
        return words, unread
    drop = {i for k in at for i in (k, k + 1)}
    return [w for i, w in enumerate(words) if i not in drop], unread


#: The ``get_clocks`` flag that adds the clocks generated from the named ones (#311).
INCLUDE_GENERATED = "-include_generated_clocks"


def _generated_patterns(word: str) -> list[str]:
    """The clock patterns of the ``get_clocks -include_generated_clocks``
    queries in an object word (#311), a brace list's elements included:
    the analysis adds every clock generated from them
    (``clocks.GeneratedClocks``). ``[]`` without one."""
    word = word.strip()
    if _is_query(word):
        inner = _split_words(word[1:-1].strip())
        if (
            inner
            and inner[0] == "get_clocks"
            and any(_canonical_flag("get_clocks", a) == INCLUDE_GENERATED for a in inner[1:])
        ):
            return [pat for _kind, pat in _object_patterns(word, "clocks")]
        return []
    if word.startswith("{") and word.endswith("}") and "[" in word:
        return [p for element in _split_words(word[1:-1]) for p in _generated_patterns(element)]
    return []


def _hierarchical_objects(word: str) -> set[tuple[str, str]]:
    """The ``(query kind, pattern)`` of the ``get_cells`` / ``get_pins`` /
    ``get_nets`` queries with ``-hierarchical`` in an object word (#521, #582), a
    brace list's elements included: they name objects at every level, and one
    without a path those of the top level only."""
    word = word.strip()
    if _is_query(word):
        inner = _split_words(word[1:-1].strip())
        if _GET_QUERY.get(inner[0]) in ("cells", "pins", "nets") and any(
            _canonical_flag(inner[0], a) in _HIERARCHICAL for a in inner[1:]
        ):
            return set(_object_patterns(word, "cells"))
        return set()
    if word.startswith("{") and word.endswith("}") and "[" in word:
        return {o for element in _split_words(word[1:-1]) for o in _hierarchical_objects(element)}
    return set()


def _every_level(word: str) -> Callable[[str, str], dict[str, object]]:
    """The ref attrs ``(query kind, pattern)`` of an object in *word* gets for
    ``-hierarchical``: present only with it."""
    found = _hierarchical_objects(word)
    return lambda kind, pattern: {"hierarchical": True} if (kind, pattern) in found else {}


def _note_paths_of_every_level(node: Node, role: str, word: str) -> None:
    """Record on *node* the paths in *word* asked with ``-hierarchical``, each with
    the *role* of the object: a pin of a black-box cell (``u_bb/A``) has no edge to
    say so (#647). Present only with one, so other commands keep their IR."""
    if found := {p for _kind, p in _hierarchical_objects(word) if re.search("[/:]", p)}:
        stored = {(str(r), str(p)) for r, p in node.attrs.get("hierarchical_objects") or ()}
        stored |= {(role, pattern) for pattern in found}
        node.attrs["hierarchical_objects"] = [list(item) for item in sorted(stored)]


def _is_query(word: str) -> bool:
    """True for an ``[get_* ...]`` / ``[all_clocks]`` object-query word."""
    if not (word.startswith("[") and word.endswith("]")):
        return False
    inner = _split_words(word[1:-1])
    return bool(inner) and inner[0] in _GET_QUERY


def _unbrace(token: str) -> list[str]:
    """A ``{a b c}`` list → its elements; a bare token → ``[token]``."""
    token = token.strip()
    if token.startswith("{") and token.endswith("}"):
        return token[1:-1].split()
    return [token] if token else []


def _case_objects(word: str) -> list[tuple[str, str]]:
    """The ``(query, pattern)`` of each object in a ``set_case_analysis`` word. A
    name without a query is a pin or port (#222), however Tcl writes the word
    (#481): ``p1/sel``, ``{p1/sel p2/sel}``, ``"p1/sel"``, ``p1/sel\\[0\\]``."""
    word = word.strip()
    if word.startswith("["):
        return _object_patterns(word, "pins")
    if _strip_word(word) == word:
        return [("pins", _name_word(word))]
    out: list[tuple[str, str]] = []
    for element in _split_words(_strip_word(word)):
        if _is_query(element):
            out += _object_patterns(element, "pins")
        elif element.startswith("{"):
            out += [("pins", name) for name in _unbrace(element)]
        else:  # Tcl takes the backslashes out of a word in quotes, not in braces
            name = _strip_word(element)
            out.append(("pins", name if word.startswith("{") else _name_word(name)))
    return out or [("pins", word)]  # an empty list, which the build then names


def _name_word(word: str) -> str:
    """The name a Tcl word gives a clock or a power domain (#531): without its
    one level of ``{}`` or ``""``, and without the backslashes Tcl takes out of a
    word that has no braces (``b\\[0\\]``)."""
    word = word.strip()
    if word.startswith("{") and word.endswith("}"):
        return word[1:-1]
    return re.sub(r"\\(.)", r"\1", _strip_word(word))


def _clock_name(word: str, *, escaped: bool = False) -> str:
    """The clock name or pattern one element of a ``get_clocks`` or ``-group``
    word stands for: as :func:`_name_word`, and the ``\\[`` and ``\\]`` that a
    pattern in braces escapes too, *escaped* when the whole word was in braces."""
    if escaped and not word.startswith(('"', "{")):
        word = f"{{{word}}}"
    return re.sub(r"\\([\[\]])", r"\1", _name_word(word))


def _clock_names(word: str) -> list[str]:
    """The clock names or patterns of a ``get_clocks`` argument or a ``-group``
    word (#531), a Tcl list: ``clk``, ``"clk"``, ``{a {b[0]}}``, ``b\\[0\\]``."""
    word = word.strip()
    if word.startswith("{") and word.endswith("}"):
        return [_clock_name(element, escaped=True) for element in _split_words(word[1:-1])]
    if len(word) >= 2 and word[0] == word[-1] == '"':
        return [_clock_name(element) for element in _split_words(_name_word(word))]
    return [_clock_name(word)] if word else []


def _options(words: list[str]) -> dict[str, str]:
    """``-flag value`` pairs from a command's words (value-less flags map to "")."""
    opts: dict[str, str] = {}
    i = 0
    while i < len(words):
        word = words[i]
        if word.startswith("-"):
            nxt = words[i + 1] if i + 1 < len(words) else ""
            if nxt and not nxt.startswith("-") and not nxt.startswith("["):
                opts[word] = nxt
                i += 2
                continue
            opts[word] = ""
        i += 1
    return opts


def _split_script(text: str, first_line: int = 1) -> list[tuple[int, str]] | None:
    """Split a Tcl script into ``(line, command text)``, braces respected (#264).

    Unlike :func:`_iter_commands`, a newline or ``;`` inside a braced word
    does not end the command, so a ``foreach``/``if`` body stays one word of
    its command. A backslash-newline is kept in the text (it never ends a
    command); ``#`` at command position starts a comment. A newline outside
    braces always ends the command, even inside an unclosed ``"`` or ``[``,
    so one stray quote cannot swallow the rest of a file. ``None`` when a
    brace is never closed: the caller then falls back to the line-based
    :func:`_iter_commands`.
    """
    out: list[tuple[int, str]] = []
    buf: list[str] = []
    line = first_line
    start = 0
    depth = brack = 0
    quote = comment = False
    i, n = 0, len(text)

    def flush() -> None:
        command = "".join(buf).strip()
        if command:
            out.append((start, command))
        buf.clear()

    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            if not comment:
                buf.append(text[i : i + 2])
            if text[i + 1] == "\n":
                line += 1
            i += 2
            continue
        if comment:
            if ch == "\n":
                comment = False
                line += 1
            i += 1
            continue
        if not buf:
            if ch.isspace() or ch == ";":
                line += ch == "\n"
                i += 1
                continue
            if ch == "#":
                comment = True
                i += 1
                continue
            start = line
        if depth == 0 and (ch == "\n" or (ch == ";" and not quote and brack == 0)):
            flush()
            quote = False
            brack = 0
            line += ch == "\n"
            i += 1
            continue
        buf.append(ch)
        line += ch == "\n"
        if depth == 0 and ch == '"':
            quote = not quote
        elif not quote or depth:
            if ch == "{":
                depth += 1
            elif ch == "}" and depth:
                depth -= 1
            elif depth == 0 and ch == "[":
                brack += 1
            elif depth == 0 and ch == "]" and brack:
                brack -= 1
        i += 1
    if depth:
        return None
    flush()
    return out


def _command_words(command: str) -> list[tuple[int, str]]:
    """The words of one :func:`_split_script` command, each with its offset;
    a backslash-newline reads as whitespace (same length, so the offsets
    index the original text)."""
    return _word_spans(command.replace("\\\n", "  "))


#: SDC commands :class:`SdcParser` turns into graph facts: those inside Tcl
#: control flow it cannot evaluate are counted (#264).
_SDC_FACT_COMMANDS = frozenset({"create_clock", "create_generated_clock"}) | _CONSTRAINT_COMMANDS

#: Cap on the commands one SDC file's Tcl evaluation runs (#264): loops
#: beyond it are not evaluated (and warned about), so a pathological file
#: stays cheap.
MAX_SDC_EVAL_COMMANDS = 20000

#: Cap on the lines the control-flow warning names (#264).
MAX_SKIPPED_LINES = 5
#: Cap on the conditions with an index it names (#476).
MAX_INDEXED = 3

_COND_TOKEN_RE = re.compile(
    r"\s*(?:(?P<op>&&|\|\||==|!=|<=|>=|<|>|!)|(?P<str>\"[^\"]*\"|\{[^{}]*\})"
    r"|(?P<var>\$\{\w+\}|\$\w+)|(?P<word>[\w.+-]+))"
)

_TRUE_WORDS = frozenset({"true", "yes", "on"})
_FALSE_WORDS = frozenset({"false", "no", "off"})

_UNKNOWN = object()

#: The data/clock edges of an edge-specific endpoint option (#297).
_EDGES = ("rise", "fall")

#: The endpoint roles of a timing exception (``-from`` / ``-through`` / ``-to``).
_ROLES = ("from", "through", "to")

#: Endpoint options: ``-from`` / ``-to`` / ``-through`` and their one-edge
#: forms ``-rise_from`` ... ``-fall_through`` (#297), each mapped to
#: ``(role, edge)``; ``edge`` is ``""`` for a plain option.
_ENDPOINT_OPTIONS: dict[str, tuple[str, str]] = {f"-{r}": (r, "") for r in _ROLES} | {
    f"-{e}_{r}": (r, e) for e in _EDGES for r in _ROLES
}

#: Options whose value is an object list (#270): an argument there that is
#: not evaluated (an unknown ``$var``, a ``[list ...]`` of one) means the
#: command is not known, so it is not read at all.
_OBJECT_OPTIONS = frozenset(
    {"-from", "-to", "-through", "-group"} | {f"-{e}_{r}" for e in _EDGES for r in _ROLES}
)

#: Cap on the conditional ``lappend`` chunks one list variable keeps (#270).
MAX_OPTIONAL_CHUNKS = 6

#: A name a command pass 1 does not follow may write (#278): a bare word,
#: ``::`` qualified or not, never a ``$var`` read or an ``-option``.
_NAME_RE = re.compile(r"(?<![\w$:-])(?:::)?([A-Za-z_]\w*)(?![\w:])")

#: Commands a ``[...]`` substitution may run without writing a variable
#: (#278), besides the ``get_*`` / ``all_*`` object queries.
_PURE_COMMANDS = frozenset(
    {"list", "llength", "lindex", "lrange", "lsearch", "lsort", "concat", "join", "split"}
    | {"expr", "string", "format"}
)


def _substitutions(text: str) -> list[str]:
    """The inner text of each outermost ``[...]`` command substitution in
    *text* (#278); a backslash-escaped bracket is literal."""
    out: list[str] = []
    depth = start = 0
    escaped = False
    for pos, ch in enumerate(text):
        if escaped:
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == "[":
            if depth == 0:
                start = pos + 1
            depth += 1
        elif ch == "]" and depth:
            depth -= 1
            if depth == 0:
                out.append(text[start:pos])
    return out


def _unevaluated(word: str) -> bool:
    """True for an object word holding a Tcl substitution not evaluated (#270)."""
    if word.startswith("{*}") or _VAR_RE.search(word):
        return True
    return word.startswith("[") and word.endswith("]") and _split_words(word[1:-1])[:1] == ["list"]


def _unevaluated_objects(words: list[str]) -> bool:
    """True when an SDC constraint command's object argument was not evaluated
    (#270): it is then not read at all, never as a form with fewer arguments."""
    head = words[0]
    if head not in _CONSTRAINT_COMMANDS:
        return False
    objects = [words[i + 1] for i, w in enumerate(words[:-1]) if w in _OBJECT_OPTIONS]
    if head in ("set_false_path", "set_case_analysis"):
        # A positional object (and set_case_analysis's value).
        values = {i + 1 for i, w in enumerate(words) if w in _OBJECT_OPTIONS}
        objects += [
            w for i, w in enumerate(words) if i and i not in values and not w.startswith("-")
        ]
    return any(_unevaluated(w) for w in objects)


def _clock_target(words: list[str]) -> str:
    """The object word of a ``create_clock`` / ``create_generated_clock``: the last
    query or list that is no option's value, NOT ``-source`` (that names the
    generated clock's master) nor ``-waveform {0 5}``. ``""`` without one."""
    values = {i + 1 for i, w in enumerate(words) if w in _CLOCK_VALUE_OPTIONS}
    objects = [w for i, w in enumerate(words) if i and i not in values and w.startswith(("[", "{"))]
    return objects[-1] if objects else ""


def _expanded_to_bare(words: list[str], spans: list[tuple[int, str]]) -> bool:
    """True for a ``set_clock_groups`` with a ``{*}`` argument that names no
    ``-group`` (#278). Pass 1 may believe a list empty that a command it does
    not follow filled, so this is never read as the bare form ("all clocks
    asynchronous"), even for a list that really is empty."""
    return (
        words[0] == "set_clock_groups"
        and "-group" not in words
        and any(w.startswith("{*}") and len(w) > 3 for _o, w in spans[1:])
    )


def _whole_groups(chunk: list[str]) -> bool:
    """True for list items that are whole ``-group X`` pairs."""
    return len(chunk) % 2 == 0 and all(w == "-group" for w in chunk[::2])


def _as_word(item: str) -> str:
    """One list element spliced back as a Tcl word (``{*}``, #270)."""
    return item if _is_query(item) else _brace(item)


#: ``set_false_path`` flag pairs that each restrict it to one half of what a
#: plain one covers (#280): ``-setup`` / ``-hold`` (one timing check) and
#: ``-rise`` / ``-fall`` (one data transition). With exactly one flag of a
#: pair the other half is still timed, so the command is no waiver; with
#: both (or neither) it is a full false path.
_FALSE_PATH_HALVES = (("check", "-setup", "-hold"), ("transition", "-rise", "-fall"))


def _false_path_halves(words: list[str]) -> dict[str, str]:
    """The half a ``set_false_path`` covers (#280), per flag pair of
    :data:`_FALSE_PATH_HALVES`: ``{"check": "hold"}`` for ``-hold`` alone.
    Empty for a full false path."""
    out: dict[str, str] = {}
    for key, *flags in _FALSE_PATH_HALVES:
        given = [flag for flag in flags if flag in words[1:]]
        if len(given) == 1:
            out[key] = given[0][1:]
    return out


def _strip_word(word: str) -> str:
    """A Tcl word without its one level of ``{}`` or ``""`` grouping."""
    if len(word) >= 2 and word[0] + word[-1] in ("{}", '""'):
        return word[1:-1]
    return word


#: One object a guard tests (#283): ``(query, name, line, negate)``, the
#: ``line`` that of the ``if``; with *negate* (#295) it holds when the object
#: does not exist (``== 0``, ``!``, an ``else`` branch).
_GuardLiteral = tuple[str, str, int, bool]


@dataclass(frozen=True)
class _AnyOf:
    """A disjunction in a guard (#295): it holds when one of *terms* does
    (``||`` of existence tests, an ``else`` of a ``&&`` guard, a chunk
    comparison)."""

    terms: frozenset[_Guard]


class _Guard(frozenset["_GuardLiteral | _AnyOf"]):
    """An ``if`` condition on object existence the SDC pass 1 keeps symbolic
    (#283): it holds when every item does, a :data:`_GuardLiteral` or an
    :class:`_AnyOf` (#295). ``get_ports -quiet NAME`` names a top-level
    port, ``get_cells -quiet PATH`` a cell, ``get_nets`` / ``get_pins`` a
    net or pin (#295); which exist is only known at analysis time, so the
    commands under it are read, each carrying the guard
    (:func:`guard_attr`)."""

    def joined(self, other: frozenset[_GuardLiteral | _AnyOf]) -> _Guard:
        """The guard of a body under both *self* and *other*."""
        return _Guard(self.union(other))


#: The empty guard: what is read unconditionally (#283).
_NO_GUARD = _Guard()

#: ``[llength ...]`` comparisons that test a collection is not empty (#283).
_NOT_EMPTY = frozenset({(">", "0"), ("!=", "0"), (">=", "1")})

#: ``[llength ...]`` comparisons that test a collection is empty (#295).
_EMPTY = frozenset({("==", "0"), ("<", "1"), ("<=", "0")})

#: Object queries whose existence a guard keeps symbolic (#283; nets and
#: pins #295).
_GUARD_QUERIES = {
    "get_ports": "ports",
    "get_cells": "cells",
    "get_nets": "nets",
    "get_pins": "pins",
}

#: SDC timing exceptions whose ``-from`` / ``-through`` / ``-to`` list a
#: ``$list`` with guarded chunks may be split into one command per chunk
#: (#304), and the commands whose trailing object list may be.
_SPLIT_EXCEPTIONS = frozenset(
    {"set_false_path", "set_multicycle_path", "set_max_delay", "set_min_delay"}
)
_SPLIT_TRAILING = frozenset({"set_input_delay", "set_output_delay", "set_case_analysis"})

#: Cap on the objects one guard tests (#295): a larger one is not known.
MAX_GUARD_LITERALS = 16

#: Cap on the distinct guards of a list's optional chunks that a
#: ``[llength $list]`` comparison is decided over (#295).
MAX_CHUNK_GUARDS = 4


def _guard_size(guard: frozenset[_GuardLiteral | _AnyOf]) -> int:
    """The number of objects *guard* tests."""
    return sum(
        sum(_guard_size(t) for t in item.terms) if isinstance(item, _AnyOf) else 1 for item in guard
    )


def _capped(guard: _Guard | None) -> _Guard | None:
    """*guard*, or ``None`` (not known) when it tests too many objects."""
    if guard is None or _guard_size(guard) > MAX_GUARD_LITERALS:
        return None
    return guard


def _any_of(guards: list[_Guard]) -> _Guard | None:
    """The guard holding when one of *guards* does (#295); ``None`` when it
    is too large."""
    terms = frozenset(guards)
    if _NO_GUARD in terms:
        return _NO_GUARD
    if len(terms) == 1:
        return next(iter(terms))
    return _capped(_Guard({_AnyOf(terms)}))


def _negated(guard: _Guard) -> _Guard | None:
    """The guard holding when *guard* (not empty) fails (#295): ``!``, an
    ``else`` branch; ``None`` when it is too large."""
    parts: list[_Guard] = []
    for item in guard:
        if isinstance(item, _AnyOf):
            # Not (a || b) is !a && !b.
            negs = [_negated(t) for t in item.terms]
            if any(n is None for n in negs):
                return None
            parts.append(_Guard(frozenset().union(*(n for n in negs if n is not None))))
        else:
            query, name, line, negate = item
            parts.append(_Guard({(query, name, line, not negate)}))
    return _any_of(parts)


def _simplified(guard: _Guard) -> _Guard:
    """*guard* without each disjunction that one of its other items already
    implies (#304): ``{a, any(a, b)}`` is ``{a}``, the guard of one part of
    a list (:meth:`_SdcScript._optional_parts`) under a test of the list."""
    out = set(guard)
    for item in sorted(guard, key=_guard_key):
        if isinstance(item, _AnyOf) and any(t <= out - {item} for t in item.terms):
            out.discard(item)
    return _Guard(out)


def _guard_key(item: _GuardLiteral | _AnyOf) -> tuple[object, ...]:
    """The order of a guard's items in :func:`guard_attr`: objects first, by
    ``(query, name, line)``, as #283 sorted them."""
    if isinstance(item, _AnyOf):
        return (1, repr(_item_attr(item)))
    return (0, *item)


def _term_key(guard: frozenset[_GuardLiteral | _AnyOf]) -> tuple[tuple[object, ...], ...]:
    """The order of the guards of an :class:`_AnyOf` in :func:`guard_attr`."""
    return tuple(sorted(_guard_key(i) for i in guard))


def _item_attr(item: _GuardLiteral | _AnyOf) -> dict[str, object]:
    if isinstance(item, _AnyOf):
        return {"any": [guard_attr(t) or [] for t in sorted(item.terms, key=_term_key)]}
    query, name, line, negate = item
    out: dict[str, object] = {"query": query, "name": name, "line": line}
    if negate:
        out["negate"] = True
    return out


def guard_attr(guard: frozenset[_GuardLiteral | _AnyOf]) -> list[dict[str, object]] | None:
    """A guard as a node attr (#283): ``[{query, name, line}]``, sorted, all
    of which must hold; ``None`` for the empty guard. Since #295 an object
    may carry ``negate: true`` (it must not exist), and an item may be
    ``{any: [guard, ...]}``, holding when one of its guards does."""
    return [_item_attr(i) for i in sorted(guard, key=_guard_key)] or None


class _SdcScript:
    """The Tcl subset the SDC pass 1 evaluates (#264).

    Literal ``set`` (as before), ``foreach`` over a braced list, a ``[list
    ...]`` or a variable holding one of those, and ``if``/``elseif``/``else``
    whose conditions compare literals, variables and ``[llength ...]`` of
    such a list (``== != < > <= >= eq ne``, ``!``, ``&&``, ``||``). Nothing
    else is evaluated: an object query (``get_cells -quiet -filter ...``)
    has no value here, so a condition or loop over one is not guessed. The
    SDC fact commands inside a body that is not evaluated are recorded in
    :attr:`skipped` (by line), and the variables such a body sets are
    forgotten. *emit* receives each evaluated command's ``(line, words)``,
    variables substituted.

    Since #270 a ``{*}`` argument is expanded and an SDC command's ``[list
    ...]`` argument evaluated when the value is known; an SDC command with
    one that is not (or an unknown ``$var`` in an object argument) is not
    emitted but recorded in :attr:`unevaluated`, never read as a form with
    fewer arguments. An ``if`` with an unknown condition whose body only
    ``lappend``s known items keeps them as optional chunks of the list
    (:attr:`optional`), which only ``set_clock_groups`` splices (the sure
    groups, a subset of the declared pairs; :attr:`partial`).

    Since #278 a ``set_clock_groups`` whose ``{*}`` names no ``-group`` is
    never read as the bare form (it is recorded in :attr:`unevaluated`),
    and a variable that a command this does not follow may write is
    forgotten (:meth:`_forget_mentioned`, :meth:`_forget_substituted`).

    Since #283 an ``if`` on ``[llength [get_ports -quiet NAME]] > 0`` (or
    ``get_cells``, ``sizeof_collection``, ``!= 0``, ``>= 1``, and ``&&`` of
    those) with a literal NAME is a :class:`_Guard`: its body is run, the
    commands it emits carry the guard (:attr:`guard`), and so does a clock
    it creates, so ``[llength [get_clocks -quiet CLK]]`` of that clock is
    the same guard. A variable the body changes is forgotten after it; a
    pure ``lappend`` body keeps its chunk with the guard, which a
    ``set_clock_groups`` splices as a guarded group (:attr:`group_guards`).

    Since #304 ``foreach VAR [get_ports -quiet NAME] {...}`` (one literal
    object) is such a guard too, ``$VAR`` bound to the object in its body
    (:meth:`_object_loop`); and an SDC command over a ``$list`` that guarded
    chunks extend is run once per chunk, under its guard
    (:meth:`_optional_parts`).
    """

    def __init__(self, emit: Callable[[int, list[str]], None]) -> None:
        self.emit = emit
        self.variables: dict[str, str] = {}
        self.skipped: set[int] = set()
        self.steps = 0
        #: Lines of SDC fact commands with an argument not evaluated (#270).
        self.unevaluated: set[int] = set()
        #: Lines of SDC fact commands with an object query whose flags are
        #: not modelled (#309), and those flags.
        self.unknown_queries: dict[int, set[str]] = {}
        #: Lines of SDC fact commands with an object query that names no object
        #: here (#609), and those queries: a command not read, and one read
        #: without a group or the source of its clock.
        self.unread_queries: dict[int, set[str]] = {}
        self.without_query: dict[int, tuple[str, set[str]]] = {}
        #: ``set_clock_groups`` line -> groups left out because a condition
        #: not evaluated may have added them (#270).
        self.partial: dict[int, int] = {}
        #: Items a list variable may hold after its known value: one chunk
        #: per ``lappend`` under a condition not evaluated (#270), with the
        #: guard it holds under (#283; ``None``: not known).
        self.optional: dict[str, list[tuple[list[str], _Guard | None]]] = {}
        #: Clocks this file's evaluated commands created (#270), with the
        #: guard each exists under (#283; ``None``: under several).
        self.clocks: dict[str, _Guard | None] = {}
        #: The guard of the commands being run (#283), read by *emit*.
        self.guard: _Guard = _NO_GUARD
        #: The guards of the emitted command's ``-group`` words, by word
        #: index (#283), read by *emit*.
        self.group_guards: dict[int, _Guard] = {}
        #: The line of the ``if`` whose condition is being read (#283).
        self._cond_line = 0
        #: The names with an index (``u/lp[0].en``) that a condition tests, which
        #: is not read then, with their first line (#476).
        self.indexed: dict[str, int] = {}
        #: Active hierarchy separator set by ``set_hierarchy_separator`` in
        #: this SDC file (#373); ``None`` when never set in this file.
        self.hierarchy_separator: str | None = None

    def _forget(self, name: str) -> None:
        """Forget a variable (and what a condition may have appended to it);
        ``::name`` is the same variable at the top level (#278)."""
        for key in {name, name.lstrip(":")}:
            self.variables.pop(key, None)
            self.optional.pop(key, None)

    def _forget_mentioned(self, text: str) -> None:
        """Forget every variable a command pass 1 does not follow may write
        (#278): each one *text* names as a bare word (``append g ...``,
        ``lassign [f] g``, ``regexp ... g``, ``eval lappend g ...``, a proc
        call ``add g`` that may ``upvar`` it, ``lappend ::g ...``), or that
        a known ``$var`` in it names. ``source`` may write any: all are
        forgotten. A stale value is never used, empty or not."""
        names = set(_NAME_RE.findall(text))
        for match in _VAR_RE.finditer(text):
            value = self.variables.get(match.group(1) or match.group(2))
            if value is not None:
                names.update(_NAME_RE.findall(value))
        if "source" in names:
            self.variables.clear()
            self.optional.clear()
            return
        for name in names & (self.variables.keys() | self.optional.keys()):
            self._forget(name)

    def _forget_substituted(self, word: str) -> None:
        """Forget the variables a ``[...]`` substitution in *word* may write
        (#278): ``set n [llength [lappend g x]]``. An object query or a pure
        command (``llength``, ``expr``...) writes none, but its own nested
        substitutions are looked at too."""
        for inner in _substitutions(word):
            words = _split_words(inner)
            head = words[0] if words else ""
            if head in _PURE_COMMANDS or head.startswith(("get_", "all_")):
                for arg in words[1:]:
                    self._forget_substituted(arg)
            else:
                self._forget_mentioned(inner)

    def run(self, text: str, first_line: int) -> bool:
        """Evaluate *text*; ``False`` when its braces do not balance."""
        commands = _split_script(text, first_line)
        if commands is None:
            return False
        for line, command in commands:
            self.command(line, command)
        return True

    def command(self, line: int, command: str) -> None:
        spans = _command_words(command)
        if not spans:
            return
        self.steps += 1
        head = spans[0][1]
        if head != "if":
            # A command substitution runs first, and may write a variable (#278).
            for _o, word in spans[1:]:
                word = word.removeprefix("{*}")
                if not word.startswith("{"):
                    self._forget_substituted(word)
        if head == "foreach" and len(spans) >= 4 and len(spans) % 2 == 0:
            self._foreach(line, command, spans)
        elif head == "if" and len(spans) >= 3:
            self._if(line, command, spans)
        elif head in ("foreach", "if", "while", "for", "proc", "switch", "catch", "eval"):
            self._skip(line, command, spans)
        else:
            head = _substitute([head], self.variables)[0]
            if head in _SDC_FACT_COMMANDS:
                parts = self._optional_parts(head, [w for _o, w in spans[1:]])
                if parts is not None:
                    self._split(line, command, spans, head, parts)
                    return
            self._simple(line, command, spans, head)

    def _simple(self, line: int, command: str, spans: list[tuple[int, str]], head: str) -> None:
        """Run one command that is not control flow, *head* substituted."""
        args, dropped, guards = self._args(head, [w for _o, w in spans[1:]])
        if args is None:
            # A ``{*}`` or ``[list ...]`` not evaluated (#270): the command's
            # arguments are not known, so it is not run at all.
            if head in _SDC_FACT_COMMANDS:
                self.unevaluated.add(line)
            elif head in ("set", "lappend") and len(spans) >= 2:
                self._forget(spans[1][1])
            else:
                self._forget_mentioned(command)
                self._skip(line, command, spans[1:])
            return
        words = [head, *args]
        if words[0] in ("set", "lappend") and len(words) >= 2 and "::" in words[1]:
            # A qualified name (#278): not followed, so forgotten.
            self._forget(words[1])
        elif words[0] == "set" and len(words) >= 3 and not words[1].startswith("-"):
            self._forget(words[1])
            self.variables[words[1]] = words[2]
        elif words[0] == "lappend" and len(words) >= 2:
            self._lappend(words)
        elif words[0] == "set_hierarchy_separator" and len(words) >= 2:
            raw_sep = words[1]
            if (raw_sep.startswith("{") and raw_sep.endswith("}")) or (
                raw_sep.startswith('"') and raw_sep.endswith('"')
            ):
                raw_sep = raw_sep[1:-1]
            if len(raw_sep) == 1 and not raw_sep.isspace():
                self.hierarchy_separator = raw_sep
        elif words[0] in _SDC_FACT_COMMANDS:
            if (
                _unevaluated_objects(words)
                or (dropped and words.count("-group") < 2)
                or _expanded_to_bare(words, spans)
            ):
                self.unevaluated.add(line)
                return
            flags = _unknown_query_flags(words)
            if flags:
                # A query whose flag changes what matches (#309): not read.
                self.unknown_queries.setdefault(line, set()).update(flags)
                return
            unread = _unread_objects(words)
            if unread:
                self.unread_queries.setdefault(line, set()).update(unread)
                return
            words, left_out = _without_unread_source(words)
            left_out |= {
                q
                for i, w in enumerate(words[:-1])
                if head == "set_clock_groups"
                and w == "-group"
                and (q := _unread_query(words[i + 1]))
            }
            if left_out:
                self.without_query.setdefault(line, (head, set()))[1].update(left_out)
            if dropped:
                self.partial[line] = self.partial.get(line, 0) + dropped
            self._record_clock(words)
            # Word i of *args* is word i + 1 of *words*.
            self.group_guards = {i + 1: g for i, g in guards.items()}
            self.emit(line, words)
            self.group_guards = {}
        else:
            # Some other command (``namespace eval``, a proc call...) whose
            # braced words may hold commands this does not run. Any
            # variable it names may be written (#278), all by ``source``.
            self._forget_mentioned(command)
            self._skip(line, command, spans[1:])

    def _optional_parts(self, head: str, raw: list[str]) -> list[tuple[_Guard, list[str]]] | None:
        """How an SDC command with a ``$list`` argument that guarded chunks
        may extend (#304) is read: ``None`` when none of *raw* reads such a
        list (a ``{*}`` word is :meth:`_args`'s); else one ``(guard,
        items)`` per part of the list (its known items unguarded, each
        chunk under its guard), run as one command each, which is what
        the command over the whole list constrains:
        an object list of a timing exception (``-from`` / ``-through`` /
        ``-to``) or the trailing object of a delay or case analysis is a
        union. Empty (not read) for any other use, an unknown chunk, or a
        guard too large."""
        at = [
            k
            for k, word in enumerate(raw)
            if not word.startswith("{*}")
            and any((m[0] or m[1]) in self.optional for m in _VAR_RE.findall(word))
        ]
        if not at:
            return None
        k = at[0]
        match = _VAR_RE.fullmatch(raw[k])
        name = (match.group(1) or match.group(2)) if match else ""
        if len(at) != 1 or not match:
            return []
        if head in _SPLIT_EXCEPTIONS:
            if not (k and raw[k - 1] in _ENDPOINT_OPTIONS):
                return []
        elif head not in _SPLIT_TRAILING or k != len(raw) - 1 or not k:
            return []
        chunks = self.optional[name]
        items = self._list(self.variables.get(name, ""))
        if items is None or any(g is None for _c, g in chunks):
            return []
        by_guard: dict[_Guard, list[str]] = {}
        if items:
            by_guard[_NO_GUARD] = list(items)
        for chunk, guard in chunks:
            if guard is not None:
                by_guard.setdefault(guard, []).extend(chunk)
        parts: list[tuple[_Guard, list[str]]] = []
        for guard, part in by_guard.items():
            joined = _capped(_simplified(self.guard.joined(guard)))
            if joined is None:
                return []
            parts.append((joined, part))
        return parts

    def _split(
        self,
        line: int,
        command: str,
        spans: list[tuple[int, str]],
        head: str,
        parts: list[tuple[_Guard, list[str]]],
    ) -> None:
        """Run an SDC command once per part of its ``$list`` argument
        (:meth:`_optional_parts`, #304), the list bound to that part and the
        command under its guard; not read at all when there are no parts."""
        if not parts:
            self.unevaluated.add(line)
            return
        match = next(
            m
            for _o, word in spans[1:]
            if (m := _VAR_RE.fullmatch(word)) and (m.group(1) or m.group(2)) in self.optional
        )
        name = match.group(1) or match.group(2)
        value, chunks, outer = self.variables[name], self.optional.pop(name), self.guard
        try:
            for guard, items in parts:
                self.variables[name] = "{" + " ".join(_as_word(item) for item in items) + "}"
                self.guard = guard
                self._simple(line, command, spans, head)
        finally:
            self.variables[name], self.optional[name], self.guard = value, chunks, outer

    def _args(self, head: str, raw: list[str]) -> tuple[list[str] | None, int, dict[int, _Guard]]:
        """A command's argument words, variables substituted and ``{*}``
        expanded (#270); for an SDC fact command, a ``[list ...]`` argument is
        evaluated to a braced list. ``None`` when one of those is not known.
        The int counts the ``-group`` pairs left out of a ``set_clock_groups``
        because a condition not evaluated may have appended them: such a
        command declares the groups that are sure, a subset of the pairs.
        A pair appended under a guard (#283) is kept: the dict maps the
        index of its ``-group`` word to the guard."""
        out: list[str] = []
        dropped = 0
        guards: dict[int, _Guard] = {}
        for word in raw:
            if word.startswith("{*}") and len(word) > 3:
                rest = word[3:]
                match = _VAR_RE.fullmatch(rest)
                chunks = self.optional.get(match.group(1) or match.group(2)) if match else None
                guarded: list[tuple[list[str], _Guard]] = []
                if match and chunks:
                    if head != "set_clock_groups" or not all(_whole_groups(c) for c, _g in chunks):
                        return None, 0, {}
                    dropped += sum(len(c) // 2 for c, g in chunks if g is None)
                    guarded = [(c, g) for c, g in chunks if g is not None]
                    rest = self.variables[match.group(1) or match.group(2)]
                items = self._list(rest)
                if items is None:
                    return None, 0, {}
                out.extend(_as_word(item) for item in items)
                for chunk, guard in guarded:
                    for k in range(0, len(chunk), 2):
                        guards[len(out) + k] = guard
                    out.extend(_as_word(item) for item in chunk)
                continue
            value = _substitute([word], self.variables)[0]
            if head in _SDC_FACT_COMMANDS and _unevaluated(value) and value.startswith("[list"):
                items = self._list(word)
                if items is None:
                    return None, 0, {}
                value = "{" + " ".join(_as_word(item) for item in items) + "}"
            out.append(value)
        return out, dropped, guards

    def _query(self, word: str) -> str | None:
        """*word*, variables substituted, when it is an object query whose
        arguments are all known (a list element, #270); else ``None``."""
        value = _substitute([word], self.variables)[0]
        if not _is_query(value) or "$" in value:
            return None
        if any(arg.startswith("[") for arg in _split_words(value[1:-1])[1:]):
            return None
        return value

    def _record_clock(self, words: list[str]) -> None:
        """Remember the name of a clock this file creates (#270), with the
        guard it is created under (#283): created unguarded once, it exists;
        under two different guards, when one of them holds (#295; ``None``:
        not known)."""
        if words[0] not in ("create_clock", "create_generated_clock"):
            return
        if "-name" in words[:-1]:
            name = _name_word(words[words.index("-name") + 1])
            held = self.clocks.get(name, self.guard)
            if held == _NO_GUARD or self.guard == _NO_GUARD:
                self.clocks[name] = _NO_GUARD
            else:
                # Created under either guard (an ``if`` and its ``else``,
                # #295): it exists when one of them holds.
                self.clocks[name] = None if held is None else _any_of([held, self.guard])

    def _body(self, line: int, command: str, span: tuple[int, str]) -> tuple[str, int]:
        """The script of a braced body word, and the line it starts on."""
        offset, word = span
        raw = command[offset : offset + len(word)]
        if raw.startswith("{") and raw.endswith("}"):
            raw = raw[1:-1]
        return raw, line + command.count("\n", 0, offset)

    def _skip(self, line: int, command: str, spans: list[tuple[int, str]]) -> None:
        """Record the SDC fact commands of the braced words in *spans* as not
        evaluated, and forget the variables they set, or that any word of
        *spans* names (#278)."""
        for span in spans:
            self._forget_mentioned(span[1])
            if not span[1].startswith("{"):
                continue
            text, body_line = self._body(line, command, span)
            for sub_line, sub in _split_script(text, body_line) or []:
                sub_spans = _command_words(sub)
                if not sub_spans:
                    continue
                head = sub_spans[0][1]
                if head in _SDC_FACT_COMMANDS:
                    self.skipped.add(sub_line)
                    continue
                if head in ("set", "lappend") and len(sub_spans) >= 2:
                    self._forget(sub_spans[1][1])
                elif head == "foreach":
                    for _o, names in sub_spans[1:-1:2]:
                        for name in _strip_word(names).split():
                            self._forget(name)
                self._skip(sub_line, sub, sub_spans[1:])

    def _list(self, word: str) -> list[str] | None:
        """The elements of a Tcl list word, ``None`` when not known here."""
        match = _VAR_RE.fullmatch(word)
        if match:
            name = match.group(1) or match.group(2)
            value = self.variables.get(name)
            if value is None or name in self.optional:
                return None
            word = value
        if word.startswith("{") and word.endswith("}"):
            return [_strip_word(w) for w in _split_words(word[1:-1])]
        if word.startswith("[") and word.endswith("]"):
            inner = _split_words(word[1:-1].replace("\\\n", "  "))
            if not inner or inner[0] != "list":
                return None
            items: list[str] = []
            for item in inner[1:]:
                if item.startswith("["):
                    query = self._query(item)
                    if query is None:
                        return None
                    items.append(query)
                    continue
                value = _substitute([item], self.variables)[0]
                if _VAR_RE.search(value) and not item.startswith("{"):
                    return None
                items.append(_strip_word(value))
            return items
        text = _strip_word(word)
        if "[" in text or "$" in text:
            return None
        return text.split()

    def _object_loop(self, line: int, word: str) -> tuple[_Guard, str] | None:
        """``foreach VAR [get_ports -quiet NAME] {...}`` (#304): a loop over
        an object query of one literal name (``get_cells`` / ``get_nets`` /
        ``get_pins`` too, or ``get_clocks`` of a clock this file created
        under a guard) runs its body once when the object exists. The guard
        that is (:meth:`_existence`, at the line of the ``foreach``) and the
        query, without ``-quiet``, that ``$VAR`` holds then; ``None`` for
        any other list."""
        query = self._query(word)
        if query is None:
            return None
        self._cond_line = line
        guard = self._existence([f"[llength {query}]"])
        if not guard:
            return None
        words = _without_quiet(_split_words(query[1:-1]))
        return guard, "[" + " ".join(words) + "]"

    def _foreach(self, line: int, command: str, spans: list[tuple[int, str]]) -> None:
        names = _strip_word(spans[1][1]).split()
        loop = self._object_loop(line, spans[2][1]) if len(spans) == 4 and len(names) == 1 else None
        if loop is not None:
            # An existence guard (#304): the body is read under it, with the
            # loop variable bound to the object; afterwards it is not known.
            guard, query = loop
            self._forget(names[0])
            self.variables[names[0]] = query
            self._branch(line, command, spans[-1], guard)
            self._forget(names[0])
            return
        pairs: list[tuple[list[str], list[str]]] = []
        for (_o, names_word), (_p, list_word) in zip(spans[1:-1:2], spans[2:-1:2], strict=True):
            items = self._list(list_word)
            names_list = _strip_word(names_word).split()
            if items is None or not names_list:
                self._skip(line, command, spans[-1:])
                for name in names_list:
                    self._forget(name)
                return
            pairs.append((names_list, items))
        rounds = max(-(-len(values) // len(names)) for names, values in pairs)
        body, body_line = self._body(line, command, spans[-1])
        for r in range(rounds):
            if self.steps > MAX_SDC_EVAL_COMMANDS:
                self._skip(line, command, spans[-1:])
                return
            for names, values in pairs:
                for k, name in enumerate(names):
                    at = r * len(names) + k
                    self._forget(name)
                    self.variables[name] = values[at] if at < len(values) else ""
            if not self.run(body, body_line):
                return

    def _if(self, line: int, command: str, spans: list[tuple[int, str]]) -> None:
        # The guard under which the branch being read is reached (#295): the
        # negation of every object-existence condition before it.
        prior = _NO_GUARD
        i = 1
        while i < len(spans):
            # Tcl substitutes a braced condition too: ``[catch {...}]`` (#278).
            self._forget_substituted(spans[i][1])
            self._cond_line = line + command.count("\n", 0, spans[i][0])
            cond = self._cond(spans[i][1])
            i += 1
            if i < len(spans) and spans[i][1] == "then":
                i += 1
            if i >= len(spans):
                return
            if isinstance(cond, _Guard):
                # An object-existence guard (#283): the body is read under it;
                # an ``else`` / ``elseif`` under its negation (#295).
                self._branch(line, command, spans[i], prior.joined(cond))
                negated = _negated(cond)
                if negated is None or _capped(prior.joined(negated)) is None:
                    if i + 1 < len(spans):
                        self._skip(line, command, spans[i + 1 :])
                    return
                prior = prior.joined(negated)
            elif cond is _UNKNOWN:
                if len(spans) - i != 1 or not self._maybe_lappend(line, command, spans[i]):
                    self._skip(line, command, spans[i:])
                return
            elif cond:
                self._branch(line, command, spans[i], prior)
                return
            i += 1
            if i >= len(spans):
                return
            if spans[i][1] == "elseif":
                i += 1
                continue
            if spans[i][1] == "else":
                i += 1
            if i < len(spans):
                self._branch(line, command, spans[i], prior)
            return

    def _branch(self, line: int, command: str, span: tuple[int, str], guard: _Guard) -> None:
        """Run one ``if`` body reached under *guard* (#283, #295): as is when
        the guard is empty; else a pure ``lappend`` body keeps its chunks
        with the guard, and any other body runs under it."""
        if not guard:
            body, body_line = self._body(line, command, span)
            self.run(body, body_line)
            return
        guard = self.guard.joined(guard)
        if not self._maybe_lappend(line, command, span, guard):
            self._guarded(line, command, span, guard)

    def _guarded(self, line: int, command: str, span: tuple[int, str], guard: _Guard) -> None:
        """Run a body under *guard* (#283): what it emits carries the guard,
        and the variables it changes are forgotten after it, since whether
        it ran is only known at analysis time."""
        variables = dict(self.variables)
        optional = {name: list(chunks) for name, chunks in self.optional.items()}
        outer, self.guard = self.guard, guard
        try:
            body, body_line = self._body(line, command, span)
            self.run(body, body_line)
        finally:
            self.guard = outer
        for name in variables.keys() | self.variables.keys():
            if variables.get(name) != self.variables.get(name):
                self._forget(name)
        for name in optional.keys() | self.optional.keys():
            if optional.get(name) != self.optional.get(name):
                self._forget(name)

    def _existence(self, tokens: list[str]) -> _Guard | None:
        """The guard a condition comparison is (#283), ``None`` when it is
        not an existence test kept symbolic: ``[llength Q]`` or
        ``[sizeof_collection Q]``, alone or ``> 0`` / ``!= 0`` / ``>= 1``,
        or an absence test ``== 0`` / ``< 1`` / ``<= 0`` (#295), where Q is
        ``get_ports`` / ``get_cells`` / ``get_nets`` / ``get_pins`` (#295)
        (``-quiet`` or not) of one literal name, or ``get_clocks`` of a
        clock this file created under a guard."""
        negate = False
        if len(tokens) == 3 and (tokens[1], tokens[2]) in _NOT_EMPTY:
            tokens = tokens[:1]
        elif len(tokens) == 3 and (tokens[1], tokens[2]) in _EMPTY:
            tokens, negate = tokens[:1], True
        if len(tokens) != 1 or not (tokens[0].startswith("[") and tokens[0].endswith("]")):
            return None
        inner = _split_words(tokens[0][1:-1])
        if len(inner) != 2 or inner[0] not in ("llength", "sizeof_collection"):
            return None
        query = self._query(inner[1])
        if query is None:
            return None
        words = _without_quiet(_split_words(query[1:-1]))
        if len(words) != 2:
            return None
        name = _strip_word(words[1])
        if not name or any(c.isspace() or c in "{}$" for c in name):
            return None
        if is_glob(name):
            if "[" in name and words[0] in _GUARD_QUERIES:
                self.indexed.setdefault(name, self._cond_line)
            return None
        guard: _Guard | None = None
        if words[0] in _GUARD_QUERIES:
            guard = _Guard({(_GUARD_QUERIES[words[0]], name, self._cond_line, False)})
        elif words[0] == "get_clocks":
            held = self.clocks.get(name)
            guard = held if held else None
        if guard is None:
            return None
        return _negated(guard) if negate else guard

    def _operand(self, token: str) -> object:
        """The value of one condition operand: a float, a string, or unknown."""
        if token.startswith("[") and token.endswith("]"):
            inner = _split_words(token[1:-1])
            if len(inner) == 2 and inner[0] == "llength":
                lengths = self._lengths(inner[1])
                if lengths is None:
                    return _UNKNOWN
                if len(lengths) == 1:
                    return float(next(iter(lengths)))
                return frozenset(float(n) for n in lengths)
            return _UNKNOWN
        if token.startswith("$"):
            value = self.variables.get(token.strip("${}"))
            if value is None:
                return _UNKNOWN
            token = value
            if "[" in token or "$" in token:
                return _UNKNOWN
        elif token.startswith('"'):
            token = _substitute([token], self.variables)[0]
            if "[" in token or "$" in token:
                return _UNKNOWN
        text = _strip_word(token)
        try:
            return float(text)
        except ValueError:
            return text

    def _tokens(self, expr: str) -> list[str] | None:
        out: list[str] = []
        i = 0
        while i < len(expr):
            if expr[i].isspace():
                i += 1
                continue
            if expr[i] == "[":
                depth, j = 0, i
                while j < len(expr):
                    depth += {"[": 1, "]": -1}.get(expr[j], 0)
                    j += 1
                    if depth == 0:
                        break
                if depth:
                    return None
                out.append(expr[i:j])
                i = j
                continue
            match = _COND_TOKEN_RE.match(expr, i)
            if not match or match.end() == i:
                return None
            out.append(match.group().strip())
            i = match.end()
        return out

    def _cond(self, word: str) -> object:
        """A condition word's truth: ``True``, ``False``, unknown, or the
        :class:`_Guard` it holds under (#283)."""
        tokens = self._tokens(_strip_word(word))
        if not tokens:
            return _UNKNOWN
        results: list[object] = []
        for disjunct in _split_tokens(tokens, "||"):
            conj = [self._compare(c) for c in _split_tokens(disjunct, "&&")]
            if any(c is False for c in conj):
                results.append(False)
            elif any(c is _UNKNOWN for c in conj):
                results.append(_UNKNOWN)
            else:
                # ``&&`` of guards (#283) is the guard of all their objects.
                guards = [c for c in conj if isinstance(c, _Guard)]
                joined = _capped(_Guard(frozenset().union(*guards))) if guards else _NO_GUARD
                results.append(_UNKNOWN if joined is None else joined or True)
        if any(r is True for r in results):
            return True
        possible = [r for r in results if r is not False]
        if not possible:
            return False
        if all(isinstance(r, _Guard) for r in possible):
            # ``||`` of guards (#295): holds when one of them does.
            either = _any_of([r for r in possible if isinstance(r, _Guard)])
            return _UNKNOWN if either is None else either or True
        return _UNKNOWN

    def _compare(self, tokens: list[str]) -> object:
        negate = False
        while tokens and tokens[0] == "!":
            negate = not negate
            tokens = tokens[1:]
        guard = self._existence(tokens)
        if guard is None and len(tokens) in (1, 3):
            operands = [self._operand(t) for t in tokens[:: len(tokens) - 1 or 1]]
            if _UNKNOWN in operands:
                return _UNKNOWN
            # An operand with several possible values (#270): the comparison
            # is known when it holds, or fails, for every one of them.
            choices = [sorted(o) if isinstance(o, frozenset) else [o] for o in operands]
            truths = {_truth(tokens, combo) for combo in itertools.product(*choices)}
            if len(truths) == 1 and _UNKNOWN not in truths:
                truth = truths.pop()
                return (not truth) if negate else truth
            decided = self._chunk_guard(tokens)
            if not isinstance(decided, _Guard):
                return _UNKNOWN if decided is None else decided != negate
            guard = decided
        if guard is None:
            return _UNKNOWN
        # ``!`` of a guard (#295) is its negation.
        guard = _negated(guard) if negate else guard
        return _UNKNOWN if guard is None else guard

    def _chunk_guard(self, tokens: list[str]) -> object:
        """A comparison of ``[llength $list]`` that only the list's guarded
        chunks (#283) decide, as a guard (#295): the disjunction, over each
        combination of their guards holding or failing, of the combinations
        where it holds. ``None`` unless every chunk has a guard, they have at
        most :data:`MAX_CHUNK_GUARDS` distinct ones and the other operand is
        known; ``True`` / ``False`` when it holds, or fails, whatever they
        are."""
        operands = tokens[:: len(tokens) - 1 or 1]
        at = [k for k, t in enumerate(operands) if t.startswith("[llength ")]
        if len(at) != 1:
            return None
        inner = _split_words(operands[at[0]][1:-1])
        match = _VAR_RE.fullmatch(inner[1]) if len(inner) == 2 else None
        name = (match.group(1) or match.group(2)) if match else ""
        chunks = self.optional.get(name)
        if not chunks or any(g is None for _c, g in chunks):
            return None
        items = self._list(self.variables.get(name, ""))
        if items is None:
            return None
        values = [self._operand(t) for t in operands]
        if any(
            v is _UNKNOWN or isinstance(v, frozenset) for k, v in enumerate(values) if k != at[0]
        ):
            return None
        sized = [(len(c), g) for c, g in chunks if g is not None]
        guards = sorted({g for _n, g in sized}, key=_term_key)
        if len(guards) > MAX_CHUNK_GUARDS:
            return self._emptiness(tokens, values, at[0], len(items), sized)
        negations: list[_Guard] = []
        for g in guards:
            neg = _negated(g)
            if neg is None:
                return None
            negations.append(neg)
        truth_of: dict[tuple[bool, ...], bool] = {}
        for held in itertools.product((True, False), repeat=len(guards)):
            on = dict(zip(guards, held, strict=True))
            values[at[0]] = float(len(items) + sum(n for n, g in sized if on[g]))
            truth = _truth(tokens, tuple(values))
            if truth is _UNKNOWN:
                return None
            truth_of[held] = bool(truth)
        terms: set[_Guard] = set()
        for held, truth in truth_of.items():
            if not truth:
                continue
            # The guards this combination needs: one whose value does not
            # change the outcome (with those already left free) is dropped.
            free: list[int] = []
            for k in range(len(guards)):
                trial = [*free, k]
                if all(
                    truth_of[
                        tuple(
                            flip[trial.index(j)] if j in trial else held[j]
                            for j in range(len(held))
                        )
                    ]
                    for flip in itertools.product((True, False), repeat=len(trial))
                ):
                    free = trial
            term = _NO_GUARD
            for k, (g, neg) in enumerate(zip(guards, negations, strict=True)):
                if k not in free:
                    term = term.joined(g if held[k] else neg)
            terms.add(term)
        if not terms:
            return False
        if _NO_GUARD in terms:
            return True
        return _any_of(sorted(terms, key=_term_key))

    def _emptiness(
        self,
        tokens: list[str],
        values: list[object],
        at: int,
        known: int,
        sized: list[tuple[int, _Guard]],
    ) -> object:
        """A ``[llength $list]`` comparison over more chunk guards than
        :data:`MAX_CHUNK_GUARDS` (#304), decided when it only tests whether
        a chunk was appended: it holds for the known items alone and for no
        more (the negation of the chunks' disjunction), or the other way
        round (their disjunction), each chunk adding at least one item.
        ``None`` otherwise."""
        truths: list[bool] = []
        for count in range(known, known + sum(n for n, _g in sized) + 1):
            values[at] = float(count)
            truth = _truth(tokens, tuple(values))
            if truth is _UNKNOWN:
                return None
            truths.append(bool(truth))
        if len(set(truths[1:])) != 1 or truths[0] == truths[1]:
            return None
        either = _any_of(sorted({g for _n, g in sized}, key=_term_key))
        if either is None or not truths[1]:
            return None if either is None else _negated(either)
        return either

    def _lengths(self, word: str) -> set[int] | None:
        """The lengths a list word may have (#270): a variable that a
        condition not evaluated may have appended to has several."""
        match = _VAR_RE.fullmatch(word)
        name = (match.group(1) or match.group(2)) if match else ""
        if name in self.optional:
            items = self._list(self.variables[name])
            if items is None:
                return None
            lengths = {len(items)}
            for chunk, _guard in self.optional[name]:
                lengths |= {n + len(chunk) for n in lengths}
            return lengths
        query = self._query(word)
        if query is not None:
            # A clock this file created exists: ``get_clocks -quiet NAME``
            # (one created under a guard, #283, is that guard instead).
            inner = _without_quiet(_split_words(query[1:-1]))
            if (
                inner[0] == "get_clocks"
                and len(inner) == 2
                and not is_glob(inner[1])
                and self.clocks.get(_strip_word(inner[1]), None) == _NO_GUARD
            ):
                return {1}
            return None
        items = self._list(word)
        return None if items is None else {len(items)}

    def _maybe_lappend(
        self, line: int, command: str, span: tuple[int, str], guard: _Guard | None = None
    ) -> bool:
        """A body run under a condition not evaluated that only ``lappend``s
        known items to known lists (#270): each append is kept as an optional
        chunk of its list, with the *guard* it holds under (#283; ``None``
        when the condition is not known). ``False`` (nothing changed) for
        any other body."""
        text, body_line = self._body(line, command, span)
        chunks: list[tuple[str, list[str]]] = []
        commands = _split_script(text, body_line)
        if commands is None:
            return False
        for _sub_line, sub in commands:
            sub_spans = _command_words(sub)
            if len(sub_spans) < 3 or sub_spans[0][1] != "lappend":
                return False
            name = sub_spans[1][1]
            if name in (target for target, _c in chunks) or name not in self.variables:
                return False
            raw = [w for _o, w in sub_spans[2:]]
            if any(name in pair for w in raw for pair in _VAR_RE.findall(w)):
                return False  # reads the list it appends to
            if self._list(self.variables[name]) is None and name not in self.optional:
                return False
            args, dropped, _g = self._args("lappend", raw)
            items = None if args is None or dropped else self._elements(args)
            if items is None:
                return False
            chunks.append((name, items))
        for name, items in chunks:
            if len(self.optional.setdefault(name, [])) >= MAX_OPTIONAL_CHUNKS:
                self._forget(name)
            else:
                self.optional[name].append((items, guard))
        return bool(chunks)

    def _lappend(self, words: list[str]) -> None:
        """``lappend NAME words...`` (substituted and expanded) on a known list."""
        name = words[1]
        items = None if name in self.optional else self._list(self.variables.get(name, "{}"))
        added = self._elements(words[2:])
        self._forget(name)
        if items is None or added is None:
            return
        self.variables[name] = "{" + " ".join(_brace(w) for w in [*items, *added]) + "}"

    def _elements(self, words: list[str]) -> list[str] | None:
        """The list elements argument *words* add, ``None`` when not known; an
        object query is kept as its text (#270)."""
        added: list[str] = []
        for word in words:
            if word.startswith("["):
                query = self._query(word)
                if query is None:
                    return None
                added.append(query)
                continue
            if "$" in word:
                return None
            added.append(_strip_word(word))
        return added


def _lines(lines: set[int]) -> str:
    """Line numbers for a warning, the first :data:`MAX_SKIPPED_LINES` shown."""
    ordered = sorted(lines)
    shown = ", ".join(map(str, ordered[:MAX_SKIPPED_LINES]))
    if len(ordered) > MAX_SKIPPED_LINES:
        shown += f" and {len(ordered) - MAX_SKIPPED_LINES} more"
    return shown


def _indexed_hint(names: Mapping[str, int]) -> str:
    """What a warning says of the conditions on *names*, each with its line, that
    have an index: ``""`` for none."""
    if not names:
        return ""
    listed = sorted(names.items(), key=lambda item: (item[1], item[0]))
    shown = ", ".join(f"{name!r} in line {line}" for name, line in listed[:MAX_INDEXED])
    more = f", +{len(listed) - MAX_INDEXED} more" if len(listed) > MAX_INDEXED else ""
    return (
        f"; a condition on a name with an index ({shown}{more}) is not read, as the graph does "
        "not tell bits, elements or loop iterations apart there: write the command outside it"
    )


def _split_tokens(tokens: list[str], op: str) -> list[list[str]]:
    """*tokens* split at each *op* token."""
    out: list[list[str]] = [[]]
    for token in tokens:
        if token == op:
            out.append([])
        else:
            out[-1].append(token)
    return out


def _truth(tokens: list[str], values: tuple[object, ...]) -> object:
    """One condition comparison (*tokens*: an operand, or ``a op b``) on the
    operands' *values*: ``True``, ``False`` or unknown."""
    if len(values) == 1:
        value = values[0]
        if isinstance(value, float):
            return value != 0
        if isinstance(value, str) and value.lower() in _TRUE_WORDS | _FALSE_WORDS:
            return value.lower() in _TRUE_WORDS
        return _UNKNOWN
    a, b = values
    op = tokens[1]
    if op in ("eq", "ne"):
        return (_text(a) == _text(b)) == (op == "eq")
    if op in ("==", "!="):
        return (a == b if type(a) is type(b) else _text(a) == _text(b)) == (op == "==")
    if op in ("<", ">", "<=", ">=") and isinstance(a, float) and isinstance(b, float):
        return {"<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[op]
    return _UNKNOWN


def _text(value: object) -> str:
    """A condition operand as Tcl compares it as a string."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _brace(item: str) -> str:
    """One list element, braced when it holds whitespace."""
    return "{" + item + "}" if not item or any(c.isspace() for c in item) else item


class _TclConstraintParser:
    """Shared pass-1 scaffolding for the SDC and UPF Tcl-subset scanners.

    Both are constrained Tcl subsets that share one tokenizer, the same
    id-deduped node emission, and the same CONSTRAINS-ref emission (object
    queries resolved in pass 2). Subclasses set :attr:`flavor`/``suffixes`` and
    implement :meth:`_scan` with their own command handlers.
    """

    #: Recorded on the FILE node's ``attrs["flavor"]`` (``"sdc"`` / ``"upf"``).
    flavor: str = ""

    def parse(self, path: Path, text: str) -> FileIR:
        """Parse one constraint file into its per-file IR. Tolerates malformed input."""
        relpath = path.as_posix()
        ir = FileIR(path=relpath)
        file_id = file_node_id(relpath)
        ir.nodes.append(
            Node(
                id=file_id,
                kind=NodeKind.FILE,
                name=path.name,
                qualified_name=relpath,
                file=relpath,
                language=Language.TCL,
                attrs={"flavor": self.flavor},
            )
        )
        try:
            self._scan(ir, relpath, file_id, text)
        except Exception as exc:  # defensive: a parser bug must not abort the build
            ir.record_parse_error(f"{relpath}: internal parser error ({exc})")
        return ir

    def _scan(self, ir: FileIR, relpath: str, file_id: str, text: str) -> None:
        raise NotImplementedError

    def _new_node(
        self,
        ir: FileIR,
        relpath: str,
        file_id: str,
        used_ids: set[str],
        kind: NodeKind,
        name: str,
        line: int,
        attrs: dict[str, object],
    ) -> Node:
        """Build a node, dedup its id by line, and emit the file's DECLARES edge."""
        # A command a Tcl loop runs again (#264) is on the same line.
        node_id = unique_node_id(decl_node_id(relpath, kind, name), used_ids, line)
        node = Node(
            id=node_id,
            kind=kind,
            name=name,
            qualified_name=name,
            file=relpath,
            line_span=(line, line),
            language=Language.TCL,
            attrs={k: v for k, v in attrs.items() if v is not None},
        )
        ir.nodes.append(node)
        ir.local_edges.append(Edge(src=file_id, dst=node.id, kind=EdgeKind.DECLARES))
        return node

    def _constrains(
        self, ir: FileIR, src_id: str, query_kind: str, pattern: str, line: int, **extra: object
    ) -> None:
        """Record a CONSTRAINS ref from *src_id* to an object query (resolved in pass 2)."""
        ir.unresolved_refs.append(
            UnresolvedRef(
                edge_kind=EdgeKind.CONSTRAINS,
                src_id=src_id,
                target_name=pattern,
                line_span=(line, line),
                attrs={"query": query_kind, "pattern": pattern, **extra},
            )
        )


class SdcParser(_TclConstraintParser):
    """SDC/XDC timing-constraint pass-1 parser (M10 first wedge, issue #25)."""

    suffixes = SDC_SUFFIXES
    flavor = "sdc"

    def _scan(self, ir: FileIR, relpath: str, file_id: str, text: str) -> None:
        """Walk the file's commands, dispatching clocks/constraints and tracking
        ``set`` vars; simple ``foreach`` / ``if`` are evaluated (#264)."""
        used_ids: set[str] = set()

        def emit(line: int, words: list[str]) -> None:
            ref_start = len(ir.unresolved_refs)
            command = words[0]
            if command in ("create_clock", "create_generated_clock"):
                self._clock(ir, relpath, file_id, used_ids, command, words, line)
            else:
                self._constraint(
                    ir, relpath, file_id, used_ids, script.steps - 1, command, words, line
                )
                if command == "set_clock_groups" and script.group_guards:
                    # Each group with the guard it holds under (#283).
                    ir.nodes[-1].attrs["group_guards"] = [
                        guard_attr(script.group_guards[i]) if i in script.group_guards else None
                        for i, word in enumerate(words)
                        if word == "-group" and i + 1 < len(words)
                    ]
            if script.guard:
                # Read only when the objects the guard names exist (#283).
                ir.nodes[-1].attrs["guard"] = guard_attr(script.guard)
            if script.hierarchy_separator is not None:
                # File-scoped ``set_hierarchy_separator`` (#373): present only
                # when explicitly set before this command in the same file.
                ir.nodes[-1].attrs["hierarchy_separator"] = script.hierarchy_separator
                for ref in ir.unresolved_refs[ref_start:]:
                    ref.attrs["hierarchy_separator"] = script.hierarchy_separator

        text = text.replace("\r\n", "\n")
        script = _SdcScript(emit)
        if not script.run(text, 1):
            # A brace that never closes: read line by line, as before #264.
            script = _SdcScript(emit)
            for line, raw_words in _iter_commands(text):
                script.command(line, " ".join(raw_words))
        # everything else (set_units, current_design, ...): ignored, not an error
        if script.skipped:
            ir.warnings.append(
                f"{relpath}: {len(script.skipped)} SDC constraint command(s) inside Tcl "
                f"control flow not evaluated (line {_lines(script.skipped)}); they "
                f"constrain nothing{_indexed_hint(script.indexed)}"
            )
        if script.unevaluated:
            ir.warnings.append(
                f"{relpath}: {len(script.unevaluated)} SDC constraint command(s) with an "
                f"argument not evaluated ({{*}}, [list ...] or an unknown variable; line "
                f"{_lines(script.unevaluated)}); they constrain nothing"
            )
        if script.unknown_queries:
            flags = set().union(*script.unknown_queries.values())
            ir.warnings.append(
                f"{relpath}: {len(script.unknown_queries)} SDC command(s) with an object "
                f"query option not modelled ({', '.join(sorted(flags))}; line "
                f"{_lines(set(script.unknown_queries))}); they constrain nothing"
            )
        if script.unread_queries:
            queries = set().union(*script.unread_queries.values())
            ir.warnings.append(
                f"{relpath}: {len(script.unread_queries)} SDC command(s) with an object "
                f"query that is not read or names nothing ({', '.join(sorted(queries))}; line "
                f"{_lines(set(script.unread_queries))}); they constrain nothing"
            )
        for line, (command, left_out) in sorted(script.without_query.items()):
            what, then = (
                ("a group", "its clocks are not declared")
                if command == "set_clock_groups"
                else ("the source of the clock", "its master is not known")
            )
            ir.warnings.append(
                f"{relpath}:{line}: {command} is read without {what} "
                f"({', '.join(sorted(left_out))} is not read or names nothing); {then}"
            )
        # A set_false_path with only one of -setup/-hold or -rise/-fall, or a
        # one-edge object, is said after linking, where false paths of every
        # SDC file and every name of the same net complete it (#307).
        for line, dropped in sorted(script.partial.items()):
            ir.warnings.append(
                f"{relpath}:{line}: set_clock_groups leaves out {dropped} group(s) that a "
                "Tcl condition not evaluated may add; their clocks are not declared"
            )

    def _clock(
        self,
        ir: FileIR,
        relpath: str,
        file_id: str,
        used_ids: set[str],
        command: str,
        words: list[str],
        line: int,
    ) -> None:
        """Emit a CLOCK node for ``create_clock``/``create_generated_clock`` and its source ref.

        The clock's net is the trailing positional object query (``-source`` only
        names a generated clock's master); a query-less clock is virtual. The
        ``-source`` objects get refs too, under a role of their own, so pass 2
        resolves them like the clock's own objects (#413).
        """
        opts = _options(words)
        generated = command == "create_generated_clock"
        name = _name_word(opts.get("-name", ""))
        values = {i + 1 for i, w in enumerate(words) if w in _CLOCK_VALUE_OPTIONS}
        target = _clock_target(words)
        # A name without a query, which is not read as an object (#532). A word
        # after an option that is not known here may be its value.
        bare = [
            _clock_name(w)
            for i, w in enumerate(words)
            if i > 0
            and i not in values
            and not w.startswith(("-", "[", "{", "$"))
            and (not words[i - 1].startswith("-") or words[i - 1] in _CLOCK_FLAGS)
        ]
        if not name:
            # An unnamed clock takes the name of its first source object.
            objs = _object_patterns(target, "ports")
            name = _clock_name(objs[0][1]) if objs else f"clk@{line}"
        own = _object_patterns(target, "ports")
        attrs: dict[str, object] = {
            "period": opts.get("-period"),
            "generated": generated or None,
            "virtual": not target or None,
            "bare": (bare if not target else None) or None,
            "master_source": opts.get("-source") or None,
            "divide_by": opts.get("-divide_by"),
            "multiply_by": opts.get("-multiply_by"),
            # The clock's own net objects, whether or not pass 2 resolves
            # them, so one that matches no net can be named (#264).
            "objects": [pat for kind, pat in own if kind in _NET_QUERIES] or None,
        }
        sources: list[tuple[str, str]] = []
        other_sources: list[list[str]] = []
        source = ""
        if generated:
            # What reads a generated clock as its source's own clock (#250):
            # the ``-source`` objects, and the options that change its
            # waveform or say it passes the source through. Present only when
            # given, so a clock without them stores what it did before.
            source = words[words.index("-source") + 1] if "-source" in words[:-1] else ""
            named = _object_patterns(source, "pins")
            sources = [(kind, pat) for kind, pat in named if kind in _NET_QUERIES]
            other_sources = [[kind, pat] for kind, pat in named if kind not in _NET_QUERIES]
            attrs["sources"] = [pat for _kind, pat in sources] or None
            for flag in _GENERATED_WAVEFORM_OPTIONS:
                if flag in words:
                    attrs[flag[1:]] = opts.get(flag) or True
            attrs["combinational"] = "-combinational" in words or None
            # The master named among the source's clocks (#311): present
            # only when given, so a clock without it stores what it did.
            if "-master_clock" in words[:-1]:
                master = _object_patterns(words[words.index("-master_clock") + 1], "clocks")
                if master:
                    attrs["master_clock"] = master[0][1]
        # The cells and clocks among them: a clock is on no such object, so each
        # is reported and binds nothing (#411).
        attrs["other_objects"] = [
            [kind, pat] for kind, pat in own if kind not in _NET_QUERIES
        ] or None
        attrs["other_sources"] = other_sources or None
        node = self._new_node(ir, relpath, file_id, used_ids, NodeKind.CLOCK, name, line, attrs)
        for objects, word, role in (
            ([(k, p) for k, p in own if k in _NET_QUERIES], target, "clock_source"),
            (sources, source, "master_source"),
        ):
            level = _every_level(word)
            _note_paths_of_every_level(node, role, word)
            for query_kind, pattern in objects:
                extra = level(query_kind, pattern)
                self._constrains(ir, node.id, query_kind, pattern, line, role=role, **extra)

    def _constraint(
        self,
        ir: FileIR,
        relpath: str,
        file_id: str,
        used_ids: set[str],
        idx: int,
        command: str,
        words: list[str],
        line: int,
    ) -> None:
        """Emit a TIMING_CONSTRAINT node for a ``set_*`` exception/delay and its -from/-to refs."""
        set_type = command[len("set_") :]
        attrs: dict[str, object] = {"set_type": set_type}
        if command == "set_false_path":
            # ``-hold`` / ``-setup`` / ``-rise`` / ``-fall`` alone (#280):
            # present only then, so a full false path stores what it did.
            attrs.update(_false_path_halves(words))
        node = self._new_node(
            ir,
            relpath,
            file_id,
            used_ids,
            NodeKind.TIMING_CONSTRAINT,
            f"{set_type}@{idx}",
            line,
            attrs,
        )
        if command == "set_clock_groups":
            self._clock_groups(ir, node, words, line)
            return
        # -from / -to / -through object queries (and the leading multicycle value).
        endpoints: dict[str, list[str]] = {}
        # A false path's get_clocks objects, so one that names no clock is
        # said as such (#298); present only when some are given.
        clock_objects: list[str] = []
        # The get_clocks objects that also add their generated clocks (#311).
        generated: set[tuple[str, str]] = set()
        # A false path's -through options, kept apart (#314): each must be
        # passed, while the objects of one option are alternatives.
        through_groups: list[list[str]] = []
        i = 1
        while i < len(words):
            word = words[i]
            if word in _ENDPOINT_OPTIONS:
                role, edge = _ENDPOINT_OPTIONS[word]  # -rise_from -> ("from", "rise")
                if i + 1 < len(words):
                    if command == "set_false_path":
                        generated.update((role, p) for p in _generated_patterns(words[i + 1]))
                    level = _every_level(words[i + 1])
                    _note_paths_of_every_level(node, role, words[i + 1])
                    if role == "through":
                        through_groups.append([])
                    for query_kind, pattern in _object_patterns(words[i + 1], "ports"):
                        endpoints.setdefault(role, []).append(pattern)
                        if role == "through":
                            through_groups[-1].append(pattern)
                        if query_kind == "clocks" and command == "set_false_path":
                            clock_objects.append(pattern)
                        if edge:
                            # The one-edge objects, also listed under the role (#297).
                            endpoints.setdefault(f"{edge}_{role}", []).append(pattern)
                        extra = level(query_kind, pattern)
                        self._constrains(ir, node.id, query_kind, pattern, line, role=role, **extra)
                    i += 2
                    continue
            elif word == "-clock" and i + 1 < len(words):
                node.attrs["clock"] = words[i + 1]
                i += 2
                continue
            elif command == "set_case_analysis" and i == 1 and not word.startswith("["):
                node.attrs["value"] = _name_word(word)
            elif command == "set_case_analysis" and not word.startswith("-"):
                asked = _strip_word(word) if word.startswith('"') else word
                level = _every_level(asked)
                _note_paths_of_every_level(node, "to", asked)
                for query_kind, pattern in _case_objects(word):
                    endpoints.setdefault("to", []).append(pattern)
                    extra = level(query_kind, pattern)
                    self._constrains(ir, node.id, query_kind, pattern, line, role="to", **extra)
            elif word.startswith("[") or word.startswith("{"):
                # A trailing/standalone object query (e.g. set_input_delay's port list).
                level = _every_level(word)
                _note_paths_of_every_level(node, "to", word)
                for query_kind, pattern in _object_patterns(word, "ports"):
                    endpoints.setdefault("to", []).append(pattern)
                    extra = level(query_kind, pattern)
                    self._constrains(ir, node.id, query_kind, pattern, line, role="to", **extra)
            elif not word.startswith("-") and i == 1:
                node.attrs["value"] = word  # multicycle count / delay value
            i += 1
        for role, names in endpoints.items():
            node.attrs[role] = names
        if clock_objects:
            node.attrs["clock_objects"] = sorted(set(clock_objects))
        if generated:
            node.attrs["include_generated_clocks"] = [list(item) for item in sorted(generated)]
        if command == "set_false_path" and len(through_groups) > 1:
            # Present only with several -through options (#314), so a
            # command with one keeps its IR.
            node.attrs["through_groups"] = through_groups

    def _clock_groups(self, ir: FileIR, node: Node, words: list[str], line: int) -> None:
        """Record ``set_clock_groups`` -group membership, async flag, and per-group clock refs."""
        node.attrs["asynchronous"] = "-asynchronous" in words or "-async" in words
        if any(w in words for w in _EXCLUSIVE_FLAGS):
            # Exclusive clocks never time against each other either (#238).
            node.attrs["exclusive"] = True
        groups: list[list[str]] = []
        # Per group, the clocks that also add their generated clocks (#311).
        generated: list[list[str]] = []
        i = 1
        while i < len(words):
            if words[i] == "-group" and i + 1 < len(words):
                members = [pat for _kind, pat in _object_patterns(words[i + 1], "clocks")]
                groups.append(members)
                generated.append(sorted(set(_generated_patterns(words[i + 1]))))
                for query_kind, pattern in _object_patterns(words[i + 1], "clocks"):
                    self._constrains(ir, node.id, query_kind, pattern, line, role="group")
                i += 2
                continue
            i += 1
        node.attrs["groups"] = groups
        if any(generated):
            node.attrs["include_generated_clocks"] = generated


#: UPF strategy command → the strategy ``kind`` recorded on its power domain.
_UPF_STRATEGY_COMMANDS = {
    "set_isolation": "isolation",
    "set_retention": "retention",
    "set_level_shifter": "level_shifter",
}

#: UPF strategy options carried verbatim into the strategy dict (``-`` stripped).
_UPF_STRATEGY_OPTIONS = (
    "-applies_to",
    "-isolation_signal",
    "-isolation_sense",
    "-clamp_value",
    "-retention_supply_set",
    "-location",
)


class UpfParser(_TclConstraintParser):
    """UPF (IEEE 1801) power-intent pass-1 parser (M10 second wedge).

    ``create_power_domain`` becomes a POWER_DOMAIN node; its ``-elements`` become
    CONSTRAINS refs to the named instances (resolved in pass 2 like SDC cells);
    ``-supply`` and the ``set_isolation``/``set_retention``/``set_level_shifter``
    strategies that name the domain via ``-domain`` are folded into its attrs.
    Supply nets/sets and unknown commands are tolerated, never fatal.
    """

    suffixes = UPF_SUFFIXES
    flavor = "upf"

    def _scan(self, ir: FileIR, relpath: str, file_id: str, text: str) -> None:
        """Two passes: emit POWER_DOMAIN nodes, then attach strategies to their -domain."""
        variables: dict[str, str] = {}
        commands: list[tuple[int, list[str]]] = []
        for line, raw_words in _iter_commands(text):
            words = _substitute(raw_words, variables)
            if words[0] == "set" and len(words) >= 3 and not words[1].startswith("-"):
                variables[words[1]] = words[2]
            commands.append((line, words))
        domains: dict[str, Node] = {}
        used_ids: set[str] = set()
        for line, words in commands:
            if words[0] == "create_power_domain" and len(words) >= 2:
                name = _name_word(words[1])
                domains[name] = self._power_domain(ir, relpath, file_id, used_ids, words, line)
        for _line, words in commands:
            if words[0] in _UPF_STRATEGY_COMMANDS:
                self._strategy(domains, words)

    def _power_domain(
        self,
        ir: FileIR,
        relpath: str,
        file_id: str,
        used_ids: set[str],
        words: list[str],
        line: int,
    ) -> Node:
        """Emit a POWER_DOMAIN node and a CONSTRAINS ref per named element instance."""
        name = _name_word(words[1])
        opts = _options(words)
        elements = _unbrace(opts.get("-elements", ""))
        attrs: dict[str, object] = {
            "elements": elements,
            "supply": opts.get("-supply") or None,
            "strategies": [],
        }
        node = self._new_node(
            ir, relpath, file_id, used_ids, NodeKind.POWER_DOMAIN, name, line, attrs
        )
        for element in elements:
            # ``.`` is the domain's own scope root (the whole design), not a child.
            if element and element != ".":
                self._constrains(ir, node.id, "cells", element, line, role="element")
        return node

    def _strategy(self, domains: dict[str, Node], words: list[str]) -> None:
        """Fold an isolation/retention/level-shifter strategy into its ``-domain`` node."""
        opts = _options(words)
        domain = domains.get(_name_word(opts.get("-domain", "")))
        if domain is None:
            return  # a strategy naming an unknown domain is dropped, not invented
        strategy: dict[str, object] = {
            "kind": _UPF_STRATEGY_COMMANDS[words[0]],
            "name": words[1] if len(words) > 1 and not words[1].startswith("-") else "",
        }
        for opt in _UPF_STRATEGY_OPTIONS:
            if opt in opts:
                strategy[opt.lstrip("-")] = opts[opt]
        strategies = domain.attrs["strategies"]
        assert isinstance(strategies, list)
        strategies.append(strategy)


#: Flow-script commands that name a design/constraint/script file → the
#: ``mode`` recorded on the REFERENCES_FILE edge.
_FLOW_FILE_COMMANDS = {
    "read_verilog": "read",
    "read_systemverilog": "read",
    "read_xilinx_verilog": "read",
    "read_vhdl": "read",
    "read_sdc": "read",
    "read_xdc": "read",
    "read_upf": "read",
    "analyze": "analyze",
    "add_files": "add",
    "add_file": "add",
    "source": "source",
}

#: Suffixes that mark a flow-command argument as a file path (not a flag value).
_FLOW_PATH_SUFFIXES = frozenset(
    {".v", ".sv", ".vh", ".svh", ".vhd", ".vhdl", ".sdc", ".xdc", ".upf", ".tcl", ".f"}
)


def _looks_like_path(token: str) -> bool:
    """Heuristic: a flow-command argument that names a file, not a flag/value.

    A bare word like ``verilog`` (a ``-format`` value) is rejected; a token
    with a directory separator or a recognized HDL/script suffix is a path.
    """
    if not token or token.startswith("-"):
        return False
    if "/" in token:
        return True
    return posixpath.splitext(token)[1].lower() in _FLOW_PATH_SUFFIXES


class TclScriptParser(_TclConstraintParser):
    """Tool-flow Tcl script pass-1 scanner (M10 third wedge).

    Records the design/constraint files a flow script reads or compiles
    (``read_verilog``/``read_vhdl``/``read_sdc``/``analyze``/``add_files``) and
    the scripts it ``source``s as REFERENCES_FILE edges to the file each names
    (``attrs["mode"]`` distinguishes ``read``/``analyze``/``add``/``source``).
    Paths are resolved relative to the script and normalized to the build-root
    relpath keyspace; pass 2 binds them to the real FILE node when the file is in
    the build, else to an unresolved stub. Only literal ``set NAME value``
    substitution is applied — Tcl is never evaluated (see ROADMAP "Risks").
    """

    suffixes = SCRIPT_SUFFIXES
    flavor = "flow"

    def _scan(self, ir: FileIR, relpath: str, file_id: str, text: str) -> None:
        """Track ``set`` vars and emit a REFERENCES_FILE ref per named file."""
        variables: dict[str, str] = {}
        script_dir = posixpath.dirname(relpath)
        for line, raw_words in _iter_commands(text):
            words = _substitute(raw_words, variables)
            command = words[0]
            if command == "set" and len(words) >= 3 and not words[1].startswith("-"):
                variables[words[1]] = words[2]
                continue
            mode = _FLOW_FILE_COMMANDS.get(command)
            if mode is None:
                continue  # unknown command (synth/place/route, etc.): ignored
            for token in words[1:]:
                for path in _unbrace(token):
                    if _looks_like_path(path):
                        self._reference(ir, file_id, script_dir, path, mode, line)

    def _reference(
        self, ir: FileIR, file_id: str, script_dir: str, path: str, mode: str, line: int
    ) -> None:
        """Emit a REFERENCES_FILE ref to *path*, normalized to the build-root keyspace.

        A relative path is resolved against the script's dir; an absolute path is
        kept verbatim and canonicalized onto the relpath keyspace by the linker
        when it falls inside the build root (#164).
        """
        rel = (
            path if posixpath.isabs(path) else posixpath.normpath(posixpath.join(script_dir, path))
        )
        ir.unresolved_refs.append(
            UnresolvedRef(
                edge_kind=EdgeKind.REFERENCES_FILE,
                src_id=file_id,
                target_name=rel,
                line_span=(line, line),
                attrs={"file_ref": True, "mode": mode, "line": line},
            )
        )
