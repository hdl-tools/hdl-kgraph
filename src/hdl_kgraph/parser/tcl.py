"""Tcl parser backends (M10) — SDC/XDC timing, UPF power intent, flow scripts.

SDC, XDC, UPF, and tool-flow ``.tcl`` are constrained Tcl subsets, so every
backend here shares one command tokenizer (and the SDC/UPF backends share the
:class:`_TclConstraintParser` node/ref scaffolding). Tcl is never *evaluated* —
only literal ``set NAME value`` substitution is attempted (see ROADMAP.md
"Risks"), plus, for SDC/XDC only, simple ``foreach`` / ``if`` over literals
and lists (:class:`_SdcScript`, #264); a constraint inside any other control
flow is warned about, never guessed. Unknown commands and malformed input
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

import posixpath
import re
from collections.abc import Callable, Iterator
from pathlib import Path

from hdl_kgraph.ids import decl_node_id, file_node_id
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
        if kind is None:
            return []
        out: list[tuple[str, str]] = []
        for arg in inner[1:]:
            for pat in _unbrace(arg):
                out.append((kind, pat))
        return out
    if word.startswith("{") and word.endswith("}"):
        return [(default_kind, name) for name in _unbrace(word)]
    if word:
        return [(default_kind, word)]
    return []


def _unbrace(token: str) -> list[str]:
    """A ``{a b c}`` list → its elements; a bare token → ``[token]``."""
    token = token.strip()
    if token.startswith("{") and token.endswith("}"):
        return token[1:-1].split()
    return [token] if token else []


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

_COND_TOKEN_RE = re.compile(
    r"\s*(?:(?P<op>&&|\|\||==|!=|<=|>=|<|>|!)|(?P<str>\"[^\"]*\"|\{[^{}]*\})"
    r"|(?P<var>\$\{\w+\}|\$\w+)|(?P<word>[\w.+-]+))"
)

_TRUE_WORDS = frozenset({"true", "yes", "on"})
_FALSE_WORDS = frozenset({"false", "no", "off"})

_UNKNOWN = object()


def _strip_word(word: str) -> str:
    """A Tcl word without its one level of ``{}`` or ``""`` grouping."""
    if len(word) >= 2 and word[0] + word[-1] in ("{}", '""'):
        return word[1:-1]
    return word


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
    """

    def __init__(self, emit: Callable[[int, list[str]], None]) -> None:
        self.emit = emit
        self.variables: dict[str, str] = {}
        self.skipped: set[int] = set()
        self.steps = 0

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
        if head == "foreach" and len(spans) >= 4 and len(spans) % 2 == 0:
            self._foreach(line, command, spans)
        elif head == "if" and len(spans) >= 3:
            self._if(line, command, spans)
        elif head in ("foreach", "if", "while", "for", "proc", "switch", "catch", "eval"):
            self._skip(line, command, spans)
        else:
            words = _substitute([w for _o, w in spans], self.variables)
            if words[0] == "set" and len(words) >= 3 and not words[1].startswith("-"):
                self.variables[words[1]] = words[2]
            elif words[0] == "lappend" and len(words) >= 2:
                self._lappend(spans)
            elif words[0] in _SDC_FACT_COMMANDS:
                self.emit(line, words)
            else:
                # Some other command (``namespace eval``, a proc call...) whose
                # braced words may hold commands this does not run.
                self._skip(line, command, spans[1:])

    def _body(self, line: int, command: str, span: tuple[int, str]) -> tuple[str, int]:
        """The script of a braced body word, and the line it starts on."""
        offset, word = span
        raw = command[offset : offset + len(word)]
        if raw.startswith("{") and raw.endswith("}"):
            raw = raw[1:-1]
        return raw, line + command.count("\n", 0, offset)

    def _skip(self, line: int, command: str, spans: list[tuple[int, str]]) -> None:
        """Record the SDC fact commands of the braced words in *spans* as not
        evaluated, and forget the variables they set."""
        for span in spans:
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
                    self.variables.pop(sub_spans[1][1], None)
                elif head == "foreach":
                    for _o, names in sub_spans[1:-1:2]:
                        for name in _strip_word(names).split():
                            self.variables.pop(name, None)
                self._skip(sub_line, sub, sub_spans[1:])

    def _list(self, word: str) -> list[str] | None:
        """The elements of a Tcl list word, ``None`` when not known here."""
        match = _VAR_RE.fullmatch(word)
        if match:
            value = self.variables.get(match.group(1) or match.group(2))
            if value is None:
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
                    return None
                value = _substitute([item], self.variables)[0]
                if _VAR_RE.search(value) and not item.startswith("{"):
                    return None
                items.append(_strip_word(value))
            return items
        text = _strip_word(word)
        if "[" in text or "$" in text:
            return None
        return text.split()

    def _foreach(self, line: int, command: str, spans: list[tuple[int, str]]) -> None:
        pairs: list[tuple[list[str], list[str]]] = []
        for (_o, names_word), (_p, list_word) in zip(spans[1:-1:2], spans[2:-1:2], strict=True):
            items = self._list(list_word)
            names_list = _strip_word(names_word).split()
            if items is None or not names_list:
                self._skip(line, command, spans[-1:])
                for name in names_list:
                    self.variables.pop(name, None)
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
                    self.variables[name] = values[at] if at < len(values) else ""
            if not self.run(body, body_line):
                return

    def _if(self, line: int, command: str, spans: list[tuple[int, str]]) -> None:
        i = 1
        while i < len(spans):
            cond = self._cond(spans[i][1])
            i += 1
            if i < len(spans) and spans[i][1] == "then":
                i += 1
            if i >= len(spans):
                return
            if cond is _UNKNOWN:
                self._skip(line, command, spans[i:])
                return
            if cond:
                body, body_line = self._body(line, command, spans[i])
                self.run(body, body_line)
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
                body, body_line = self._body(line, command, spans[i])
                self.run(body, body_line)
            return

    def _operand(self, token: str) -> object:
        """The value of one condition operand: a float, a string, or unknown."""
        if token.startswith("[") and token.endswith("]"):
            inner = _split_words(token[1:-1])
            if len(inner) == 2 and inner[0] == "llength":
                items = self._list(inner[1])
                return _UNKNOWN if items is None else float(len(items))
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
        """A condition word's truth: ``True``, ``False`` or unknown."""
        tokens = self._tokens(_strip_word(word))
        if not tokens:
            return _UNKNOWN
        results: list[object] = []
        for disjunct in _split_tokens(tokens, "||"):
            conj = [self._compare(c) for c in _split_tokens(disjunct, "&&")]
            if False in conj:
                results.append(False)
            elif _UNKNOWN in conj:
                results.append(_UNKNOWN)
            else:
                results.append(True)
        if True in results:
            return True
        return _UNKNOWN if _UNKNOWN in results else False

    def _compare(self, tokens: list[str]) -> object:
        negate = False
        while tokens and tokens[0] == "!":
            negate = not negate
            tokens = tokens[1:]
        if len(tokens) == 1:
            value = self._operand(tokens[0])
            if isinstance(value, float):
                truth: object = value != 0
            elif isinstance(value, str) and value.lower() in _TRUE_WORDS | _FALSE_WORDS:
                truth = value.lower() in _TRUE_WORDS
            else:
                return _UNKNOWN
        elif len(tokens) == 3:
            a, b = self._operand(tokens[0]), self._operand(tokens[2])
            if a is _UNKNOWN or b is _UNKNOWN:
                return _UNKNOWN
            op = tokens[1]
            if op in ("eq", "ne"):
                truth = (_text(a) == _text(b)) == (op == "eq")
            elif op in ("==", "!="):
                truth = (a == b if type(a) is type(b) else _text(a) == _text(b)) == (op == "==")
            elif op in ("<", ">", "<=", ">=") and isinstance(a, float) and isinstance(b, float):
                truth = {"<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[op]
            else:
                return _UNKNOWN
        else:
            return _UNKNOWN
        return (not truth) if negate else truth

    def _lappend(self, spans: list[tuple[int, str]]) -> None:
        name = spans[1][1]
        current = self.variables.get(name, "{}")
        items = self._list(current)
        added: list[str] = []
        for _o, word in spans[2:]:
            if word.startswith("["):
                items = None
                break
            value = _substitute([word], self.variables)[0]
            if "$" in value:
                items = None
                break
            added.append(_strip_word(value))
        if items is None:
            self.variables.pop(name, None)
            return
        self.variables[name] = "{" + " ".join(_brace(w) for w in [*items, *added]) + "}"


def _split_tokens(tokens: list[str], op: str) -> list[list[str]]:
    """*tokens* split at each *op* token."""
    out: list[list[str]] = [[]]
    for token in tokens:
        if token == op:
            out.append([])
        else:
            out[-1].append(token)
    return out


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
        node_id = decl_node_id(relpath, kind, name)
        if node_id in used_ids:
            node_id = f"{node_id}@{line}"
        # A command a Tcl loop runs again (#264) is on the same line.
        base, again = node_id, 1
        while node_id in used_ids:
            again += 1
            node_id = f"{base}#{again}"
        used_ids.add(node_id)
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
            command = words[0]
            if command in ("create_clock", "create_generated_clock"):
                self._clock(ir, relpath, file_id, used_ids, command, words, line)
            else:
                self._constraint(
                    ir, relpath, file_id, used_ids, script.steps - 1, command, words, line
                )

        text = text.replace("\r\n", "\n")
        script = _SdcScript(emit)
        if not script.run(text, 1):
            # A brace that never closes: read line by line, as before #264.
            script = _SdcScript(emit)
            for line, raw_words in _iter_commands(text):
                script.command(line, " ".join(raw_words))
        # everything else (set_units, current_design, ...): ignored, not an error
        if script.skipped:
            lines = sorted(script.skipped)
            shown = ", ".join(map(str, lines[:MAX_SKIPPED_LINES]))
            if len(lines) > MAX_SKIPPED_LINES:
                shown += f" and {len(lines) - MAX_SKIPPED_LINES} more"
            ir.warnings.append(
                f"{relpath}: {len(lines)} SDC constraint command(s) inside Tcl control "
                f"flow not evaluated (line {shown}); they constrain nothing"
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
        names a generated clock's master); a query-less clock is virtual.
        """
        opts = _options(words)
        generated = command == "create_generated_clock"
        name = opts.get("-name", "")
        # The clock's own net is the trailing positional object query (the last
        # non-flag word that is an object query) — NOT ``-source`` (that names
        # the generated clock's master, recorded only in attrs) nor any other
        # option's value (``-waveform {0 5}``, ``-edges {1 3 5}``).
        values = {i + 1 for i, w in enumerate(words) if w in _CLOCK_VALUE_OPTIONS}
        positionals = [
            w
            for i, w in enumerate(words)
            if i > 0
            and i not in values
            and not w.startswith("-")
            and (w.startswith("[") or w.startswith("{"))
        ]
        target = positionals[-1] if positionals else ""
        if not name:
            # An unnamed clock takes the name of its first source object.
            objs = _object_patterns(target, "ports")
            name = objs[0][1] if objs else f"clk@{line}"
        attrs: dict[str, object] = {
            "period": opts.get("-period"),
            "generated": generated or None,
            "virtual": not target or None,
            "master_source": opts.get("-source") or None,
            "divide_by": opts.get("-divide_by"),
            "multiply_by": opts.get("-multiply_by"),
            # The clock's own net objects, whether or not pass 2 resolves
            # them, so one that matches no net can be named (#264).
            "objects": [
                pat
                for kind, pat in _object_patterns(target, "ports")
                if kind in ("ports", "pins", "nets")
            ]
            or None,
        }
        if generated:
            # What reads a generated clock as its source's own clock (#250):
            # the ``-source`` objects, and the options that change its
            # waveform or say it passes the source through. Present only when
            # given, so a clock without them stores what it did before.
            source = words[words.index("-source") + 1] if "-source" in words[:-1] else ""
            attrs["sources"] = [
                pat
                for kind, pat in _object_patterns(source, "pins")
                if kind in ("ports", "pins", "nets")
            ] or None
            for flag in _GENERATED_WAVEFORM_OPTIONS:
                if flag in words:
                    attrs[flag[1:]] = opts.get(flag) or True
            attrs["combinational"] = "-combinational" in words or None
        node = self._new_node(ir, relpath, file_id, used_ids, NodeKind.CLOCK, name, line, attrs)
        for query_kind, pattern in _object_patterns(target, "ports"):
            self._constrains(ir, node.id, query_kind, pattern, line, role="clock_source")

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
        i = 1
        while i < len(words):
            word = words[i]
            if word in (
                "-from",
                "-to",
                "-through",
                "-rise_from",
                "-fall_from",
                "-rise_to",
                "-fall_to",
            ):
                role = word.lstrip("-").split("_")[-1]  # rise_from -> from
                if i + 1 < len(words):
                    for query_kind, pattern in _object_patterns(words[i + 1], "ports"):
                        endpoints.setdefault(role, []).append(pattern)
                        self._constrains(ir, node.id, query_kind, pattern, line, role=role)
                    i += 2
                    continue
            elif word == "-clock" and i + 1 < len(words):
                node.attrs["clock"] = words[i + 1]
                i += 2
                continue
            elif word.startswith("[") or word.startswith("{"):
                # A trailing/standalone object query (e.g. set_input_delay's port list).
                for query_kind, pattern in _object_patterns(word, "ports"):
                    endpoints.setdefault("to", []).append(pattern)
                    self._constrains(ir, node.id, query_kind, pattern, line, role="to")
            elif command == "set_case_analysis" and i > 1 and not word.startswith("-"):
                # A bare object name (``set_case_analysis 0 scan_mode``): a pin
                # or port, resolved like ``get_pins`` (#222).
                endpoints.setdefault("to", []).append(word)
                self._constrains(ir, node.id, "pins", word, line, role="to")
            elif not word.startswith("-") and i == 1:
                node.attrs["value"] = word  # multicycle count / delay value
            i += 1
        for role, names in endpoints.items():
            node.attrs[role] = names

    def _clock_groups(self, ir: FileIR, node: Node, words: list[str], line: int) -> None:
        """Record ``set_clock_groups`` -group membership, async flag, and per-group clock refs."""
        node.attrs["asynchronous"] = "-asynchronous" in words or "-async" in words
        if any(w in words for w in _EXCLUSIVE_FLAGS):
            # Exclusive clocks never time against each other either (#238).
            node.attrs["exclusive"] = True
        groups: list[list[str]] = []
        i = 1
        while i < len(words):
            if words[i] == "-group" and i + 1 < len(words):
                members = [pat for _kind, pat in _object_patterns(words[i + 1], "clocks")]
                groups.append(members)
                for query_kind, pattern in _object_patterns(words[i + 1], "clocks"):
                    self._constrains(ir, node.id, query_kind, pattern, line, role="group")
                i += 2
                continue
            i += 1
        node.attrs["groups"] = groups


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
                domains[words[1]] = self._power_domain(ir, relpath, file_id, used_ids, words, line)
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
        name = words[1]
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
        domain = domains.get(opts.get("-domain", ""))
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
