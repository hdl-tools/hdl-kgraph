"""How VHDL identifiers compare (#436): the one place that knows.

A *basic* identifier (``Data_Q``) is case-insensitive (IEEE 1076 §15.4.2);
pass 1 stores it in lower case. An *extended* identifier (``\\N_Ext\\``,
§15.4.3) is case-sensitive, and differs from every basic one: pass 1 stores
it as written, its backslashes included (a doubled one inside stands for one
and stays doubled). :func:`vhdl_name` makes that stored form,
:func:`vhdl_name_matches` compares a stored name with a pattern.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from fnmatch import fnmatchcase
from functools import lru_cache
from typing import Any, NamedTuple

#: One extended identifier, as a regex to embed in others.
EXTENDED_ID = r"\\(?:[^\\\n]|\\\\)+\\"

_FOLD_RE = re.compile(rf"{EXTENDED_ID}|[^\\]+|\\")
_EXTENDED_RE = re.compile(EXTENDED_ID)
#: The literals and identifiers of a VHDL expression, leftmost first, so that
#: neither ``'\'`` nor ``"a\b"`` opens an extended identifier.
_WORDS_RE = re.compile(
    rf"""(?P<name>{EXTENDED_ID}|[A-Za-z_][A-Za-z0-9_$]*(?!["\w$]))"""
    r"""|'.'|(?:\d*[A-Za-z]+)?"[^"\n]*"|\w+"""
)


#: Reserved since VHDL-2008, and names before it.
_NEW_WORDS = frozenset({"force", "release"})


def is_extended(name: str) -> bool:
    """Whether *name* is one VHDL extended identifier (``\\N\\``)."""
    return _EXTENDED_RE.fullmatch(name) is not None


def vhdl_name(text: str) -> str:
    """The VHDL name *text* as the graph stores it: basic identifiers in
    lower case, extended ones as written. *text* may join several
    (``rec.\\F\\(3)`` keeps ``\\F\\``). ``\\force\\`` is ``force``, the only way to write
    that name since VHDL-2008 (:func:`read_new_words`)."""
    if "\\" not in text:
        return text.lower()
    return _FOLD_RE.sub(_folded, text)


def plain_name(name: str) -> str:
    """The name of the net itself: ``v`` for the stored ``work.pk.v`` (#573)."""
    return name.rpartition(".")[2] if name.startswith("work.") else name


def plain_names(names: Iterable[str]) -> list[str]:
    return sorted(set(map(plain_name, names)))


def _folded(part: re.Match[str]) -> str:
    if len(part[0]) > 2 and part[0][0] == "\\":
        return part[0][1:-1] if part[0][1:-1] in _NEW_WORDS else part[0]
    return part[0].lower()


def vhdl_identifiers(text: str) -> list[str]:
    """The identifiers of the VHDL expression *text*, as written, in order;
    literals (``x"AB"``, ``'\\'``) hold none."""
    return [m["name"] for m in _WORDS_RE.finditer(text) if m["name"]]


def vhdl_renamed(text: str, name: Callable[[str], str]) -> str:
    """The VHDL expression *text* with *name* of each identifier (:func:`vhdl_name`) in
    its place, but for those after a ``.`` or a ``'``: a field or an attribute."""

    def renamed(m: re.Match[str]) -> str:
        if not m["name"] or text[: m.start()].rstrip()[-1:] in (".", "'"):
            return m[0]
        return name(vhdl_name(m["name"]))

    return _WORDS_RE.sub(renamed, text)


def vhdl_name_matches(name: str, pattern: str) -> bool:
    """Whether the VHDL name *name* matches the glob or exact *pattern*: its
    basic identifiers in any case, its extended ones exactly (``\\N*`` does
    not match ``\\n_ext\\``). In an extended identifier of the pattern
    (``\\bus[3]\\``) the brackets are part of the name, not a glob class."""
    if "\\" not in name:
        return fnmatchcase(name.lower(), pattern.lower())
    return fnmatchcase(_marked_name(name), _marked_pattern(pattern))


def mixed_name_matches(names: Iterable[tuple[str, bool]], pattern: str) -> bool:
    """Whether *names* joined by ``_`` match the glob or exact *pattern*, each
    ``(name, VHDL)`` by its own language (#479): a VHDL one as
    :func:`vhdl_name_matches` compares it, any other case-sensitively."""
    joined = "_".join(_marked_name(n) if vhdl else "".join(map(_mark, n)) for n, vhdl in names)
    return fnmatchcase(joined, _marked_pattern(pattern))


def _mark(ch: str) -> str:
    """The stand-in for the letter *ch* of a case-sensitive name: a private
    character, so a pattern can tell it from a basic identifier's letter."""
    if ch.lower() == ch.upper() or ord(ch) > 0xFFFF:
        return ch
    return chr(0xF0000 + ord(ch))


@lru_cache(maxsize=4096)
def _marked_name(name: str) -> str:
    return _EXTENDED_RE.sub(lambda m: "".join(map(_mark, m[0])), vhdl_name(name))


@lru_cache(maxsize=4096)
def _marked_pattern(pattern: str) -> str:
    """*pattern* for :func:`_marked_name`: a letter outside an extended
    identifier of its own (``*_Ext\\``) is either a basic letter, in any
    case, or that very letter of an extended one."""
    out: list[str] = []
    at = 0
    while at < len(pattern):
        ch = pattern[at]
        if ch == "\\" and (whole := _EXTENDED_RE.match(pattern, at)):
            out.extend("[[]" if c == "[" else _mark(c) for c in whole[0])
            at = whole.end()
            continue
        end = pattern.find("]", at + (3 if pattern[at + 1 : at + 2] == "!" else 2))
        if ch == "[" and end > 0:
            body = pattern[at + 1 : end]
            negate = "!" if body.startswith("!") else ""
            body = body.removeprefix("!")
            marked = "".join(map(_mark, body))
            out.append(f"[{negate}{body.lower()}{marked if marked != body else ''}]")
            at = end + 1
            continue
        mark = _mark(ch)
        out.append(ch if mark == ch else f"[{ch.lower()}{mark}]")
        at += 1
    return "".join(out)


# -- hierarchical names of SystemVerilog (#571) -------------------------------------


class HierStep(NamedTuple):
    """One name of a hierarchical name, and the selects behind it (``[0]``)."""

    name: str
    selects: str = ""


_STEP_NAME_RE = re.compile(r"\\\S+|[A-Za-z_][\w$]*")


def hier_steps(text: str) -> list[HierStep]:
    """The steps of the hierarchical name *text* (``g[0].u.q``), one for a plain name;
    none if it is anything else. The backslash of an escaped name stays, as pass 1
    stores it."""
    steps: list[HierStep] = []
    at, end = 0, len(text)

    def blanks() -> None:
        nonlocal at
        while at < end and text[at].isspace():
            at += 1

    while True:
        blanks()
        match = _STEP_NAME_RE.match(text, at)
        if match is None:
            return []
        at = match.end()
        blanks()
        start = at
        while at < end and text[at] == "[":
            depth = 0
            while at < end:
                depth += {"[": 1, "]": -1}.get(text[at], 0)
                at += 1
                if not depth:
                    break
            if depth:
                return []
            blanks()
        steps.append(HierStep(match[0], "".join(text[start:at].split())))
        if at == end:
            return steps
        if text[at] != ".":
            return []
        at += 1


def hier_name(steps: Iterable[HierStep]) -> str:
    """The stored form of the hierarchical name of *steps*: no blank but the one that
    ends an escaped name, no select behind the last step."""
    held = list(steps)
    out = [f"{s.name}{' ' if s.name[0] == chr(92) else ''}{s.selects}" for s in held[:-1]]
    return ".".join([*out, held[-1].name])


def is_hier_name(name: str) -> bool:
    """Whether the stored *name* of a net has several steps. The dot of an escaped
    name (``\\a.b``) and that of a VHDL one say nothing."""
    return "." in name and len(hier_steps(name)) > 1


def any_element(name: str) -> str:
    """The hierarchical *name* as another unit has to read it: ``*`` for each index that
    is no number, as a parameter of that name is another one there (#727)."""
    steps = hier_steps(name.removeprefix("."))
    if not any(step.selects for step in steps):
        return name
    held = [
        step._replace(
            selects=re.sub(r"\[(?!\d+\])(?:[^\[\]]|\[[^\[\]]*\])*\]", "[*]", step.selects)
        )
        for step in steps
    ]
    return "." * name.startswith(".") + hier_name(held)


# -- external names of VHDL (#571) ---------------------------------------------------


class ExternalPath(NamedTuple):
    """The path of an external name."""

    #: From the top level (``.tb.u.q``).
    root: bool
    #: How many regions up it starts: the number of ``^.``.
    up: int
    steps: tuple[HierStep, ...]
    #: From the architecture, wherever in it the name is used: that of an alias.
    unit: bool = False

    def of_alias(self, around: Iterable[str]) -> ExternalPath:
        """The path as an alias has it that is declared in the generate statements and
        blocks *around*: it starts there, not where the alias is used."""
        if self.root or self.unit:
            return self
        labels = [HierStep(label) for label in around]
        out = len(labels) - self.up
        return ExternalPath(False, max(-out, 0), (*labels[: max(out, 0)], *self.steps), unit=True)


_EXTERNAL_RE = re.compile(
    rf"""--[^\n]*|/\*.*?\*/|"[^"\n]*"|'.'|{EXTENDED_ID}"""
    rf"""|<<\s*(?P<kind>signal|variable)\b(?P<path>(?:--[^\n]*|/\*.*?\*/|{EXTENDED_ID}|-(?!-)|/(?!\*)|[^\\:>/-])*):"""
    r"""[^<>"]*>>""",
    re.IGNORECASE | re.DOTALL,
)
_PATH_STEP_RE = re.compile(rf"\s*(?P<name>{EXTENDED_ID}|[A-Za-z]\w*)\s*(?P<index>\([^()]*\)\s*)?")
_STORED_RE = re.compile(r"\\<<(?:[^\\]|\\\\)+>>\\")


def _path_steps(text: str) -> tuple[HierStep, ...]:
    steps, at = [], 0
    while (found := _PATH_STEP_RE.match(text, at)) is not None:
        index = (found["index"] or "").strip()
        steps.append(
            HierStep(vhdl_name(found["name"]), f"[{index[1:-1].strip()}]" if index else "")
        )
        at = found.end()
        if at == len(text):
            return tuple(steps)
        if text[at] != ".":
            break
        at += 1
    return ()


def external_name(path: ExternalPath) -> str:
    """How the graph stores the external name with *path*: as an extended identifier
    (``\\<<.tb.u.q>>\\``), so that it is one name to all that reads VHDL. That of an
    alias starts with a ``~``."""
    before = "." if path.root else "~" * path.unit + "^." * path.up
    steps = ".".join(step.name + step.selects for step in path.steps)
    return "\\<<" + (before + steps).replace("\\", "\\\\") + ">>\\"


def external_path(name: str) -> ExternalPath | None:
    """The path that the stored *name* says, ``None`` if it is no external name."""
    if not name.startswith("\\<<") or _STORED_RE.fullmatch(name) is None:
        return None
    text = name[3:-3].replace("\\\\", "\\")
    path = _read_path(re.sub(r"\[([^]]*)\]", r"(\1)", text.removeprefix("~")))
    return path._replace(unit=True) if path is not None and text[0] == "~" else path


def _read_path(text: str) -> ExternalPath | None:
    text, up = text.strip(), 0
    root = text.startswith(".")
    if root:
        text = text[1:]
    while text.startswith("^"):
        text, up = text[1:].lstrip().removeprefix(".").lstrip(), up + 1
    steps = _path_steps(text)
    return ExternalPath(root, up, steps) if steps else None


def read_external_names(source: str) -> str:
    """The VHDL *source* with each external name of a signal or a variable replaced by
    its stored form, on the same lines: ``<<signal @work.pk.v : t>>`` by ``work.pk.v``."""

    def stored(found: re.Match[str]) -> str:
        if not found["kind"]:
            return found[0]
        text = re.sub(r"--[^\n]*|/\*.*?\*/", " ", found["path"], flags=re.DOTALL).strip()
        if text.startswith("@"):
            names = _path_steps(text[1:])
            out = ".".join(step.name for step in names)
        else:
            path = _read_path(text)
            out = external_name(path) if path is not None else ""
        return out + "\n" * found[0].count("\n") if out else found[0]

    return _EXTERNAL_RE.sub(stored, source) if "<<" in source else source


#: A comment, and what may hold the start of one.
_COMMENT_RE = re.compile(
    rf"""(?P<comment>--[^\n]*|/\*.*?\*/)|"[^"\n]*"|'.'|{EXTENDED_ID}""", re.DOTALL
)


def without_comments(source: str) -> str:
    """The VHDL *source* with a blank for each character of a comment, so that no reader of
    the syntax tree meets one between two parts of a statement."""

    def blank(found: re.Match[str]) -> str:
        return re.sub(r"[^\n]", " ", found[0]) if found["comment"] else found[0]

    return _COMMENT_RE.sub(blank, source) if "--" in source or "/*" in source else source


_TOKEN_RE = re.compile(
    rf"""(?P<blank>\s+|--[^\n]*|/\*.*?\*/)|"[^"\n]*"|'.'|{EXTENDED_ID}|(?P<word>[A-Za-z]\w*)"""
    r"""|<=|>=|/=|=>|:=|\*\*|\?\?|.""",
    re.DOTALL,
)
#: The words that go on with an expression or end it, and start none.
_BEHIND_A_VALUE = frozenset(
    {
        *("after", "downto", "else", "generate", "is", "loop", "mod", "range", "rem", "rol"),
        *("ror", "sla", "sll", "sra", "srl", "then", "to", "when"),
    }
)


def read_new_words(source: str) -> str:
    """The VHDL *source* with its names ``force`` and ``release`` as extended identifiers,
    which the grammar reads: they are names in a file of VHDL-93, all of them or none.
    One use where the statements ``a <= force d;`` and ``a <= release;`` have no such word
    shows it. ``a <= release;`` alone may be either and is taken for the statement."""
    if re.search(r"\b(?:force|release)\b", source, re.IGNORECASE) is None:
        return source
    tokens = [m for m in _TOKEN_RE.finditer(source) if m["blank"] is None]
    texts = ["", *(m[0].lower() for m in tokens), "", "", ""]
    found = [i for i, m in enumerate(tokens, 1) if m["word"] and texts[i] in _NEW_WORDS]
    if all(_is_statement(texts, i) for i in found):
        return source
    out, end = [], 0
    for at in (tokens[i - 1] for i in found):
        out += [source[end : at.start()], f"\\{at[0].lower()}\\"]
        end = at.end()
    return "".join(out) + source[end:]


def _is_statement(texts: list[str], at: int) -> bool:
    """Whether the word *at* may be that of a force or a release assignment."""
    if texts[at - 1] != "<=":
        return False
    behind = texts[at + 1]
    if texts[at] == "release":
        return behind == ";" or (behind in ("in", "out") and texts[at + 2] == ";")
    starts = behind[:1].isalnum() or behind[:1] in ("\\", '"', "(", "+", "-", "?")
    # ``'1'`` is a value, the tick alone that of an attribute.
    return (starts or len(behind) == 3) and behind not in _BEHIND_A_VALUE


def generate_scope(attrs: Mapping[str, Any], loop: str = "[]") -> list[str]:
    """The generate blocks around a node, outermost first, from its
    ``attrs["generate"]`` (#826): each by its label, an unnamed one by its IEEE
    1800 27.6 name (``attrs["implicit_blocks"]``), a loop's followed by *loop*
    (``g[]``, or ``g[*]`` to show it)."""
    implicit = list(attrs.get("implicit_blocks") or ())
    out = []
    for at, scope in enumerate(attrs.get("generate") or ()):
        text = str(scope)
        label = text.removesuffix("[]") or (str(implicit[at]) if at < len(implicit) else "")
        out.append(label + (loop if text.endswith("[]") else ""))
    return out
