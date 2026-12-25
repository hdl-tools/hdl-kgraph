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
from collections.abc import Callable, Iterable
from fnmatch import fnmatchcase
from functools import lru_cache
from typing import NamedTuple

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


def is_extended(name: str) -> bool:
    """Whether *name* is one VHDL extended identifier (``\\N\\``)."""
    return _EXTENDED_RE.fullmatch(name) is not None


def vhdl_name(text: str) -> str:
    """The VHDL name *text* as the graph stores it: basic identifiers in
    lower case, extended ones as written. *text* may join several
    (``rec.\\F\\(3)`` keeps ``\\F\\``)."""
    if "\\" not in text:
        return text.lower()
    return _FOLD_RE.sub(lambda m: m[0] if len(m[0]) > 2 and m[0][0] == "\\" else m[0].lower(), text)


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
