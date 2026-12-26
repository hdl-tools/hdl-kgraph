"""Safe constant integer expression evaluator for HDL parameter bounds (#370).

Evaluates constant parameter, localparam, generic, loop-bound and array-dimension
expressions in SystemVerilog and VHDL without executing arbitrary code. Returns
``None`` whenever an expression contains an unknown identifier, unsupported
syntax, or invalid arithmetic (e.g. division by zero).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from hdl_kgraph.names import EXTENDED_ID, vhdl_name

_TOKEN_RE = re.compile(
    r"\s*(?:"
    r"(?P<based>(?:\d[\d_]*)?'[sS]?(?:[dD][0-9_]+|[hH][0-9a-fA-F_]+|[bB][01_]+|[oO][0-7_]+))"
    r"|(?P<int>\d[\d_]*)"
    r"|(?P<clog2>\$clog2)\b"
    r"|(?P<ident>[A-Za-z_][A-Za-z0-9_$]*)"
    r"|(?P<op>\*\*|<<|>>|<=|>=|==|!=|/=|&&|\|\||[+\-*/%&|^~!<>=?:()])"
    r")"
)
#: A VHDL extended identifier (#436).
_EXTENDED_RE = re.compile(rf"\s*(?P<ident>{EXTENDED_ID})")
_BASED_RE = re.compile(r"'(?:[sS])?([dDhHbBoO])([0-9a-fA-F_]+)$")
#: ``16#1F#`` of VHDL.
_VHDL_BASED_RE = re.compile(
    r"(?<![\w#])(\d[\d_]*)#([0-9a-f_]+)#(?:e\+?(\d+))?(?!\w)", re.IGNORECASE
)
_BASES = {"d": 10, "h": 16, "b": 2, "o": 8}
_MAX_SHIFT = 64


def based_literals(text: str) -> str:
    """*text* with ``16#1F#`` as ``31``."""

    def number(found: re.Match[str]) -> str:
        base = int(found[1].replace("_", ""))
        try:
            return str(int(found[2].replace("_", ""), base) * base ** min(int(found[3] or 0), 64))
        except ValueError:
            return found[0]

    return _VHDL_BASED_RE.sub(number, text) if "#" in text else text


def _tokenize(expr: str, ci: bool) -> list[tuple[str, str]] | None:
    tokens: list[tuple[str, str]] = []
    pos = 0
    n = len(expr)
    while pos < n:
        m = _TOKEN_RE.match(expr, pos) or (_EXTENDED_RE.match(expr, pos) if ci else None)
        if m is None:
            return None
        pos = m.end()
        kind = m.lastgroup
        if kind is None:
            continue
        text = m.group(kind)
        if ci and kind == "ident":
            low = text.lower()
            if low == "mod":
                tokens.append(("op", "%"))
                continue
            if low == "and":
                tokens.append(("op", "&&"))
                continue
            if low == "or":
                tokens.append(("op", "||"))
                continue
            if low == "not":
                tokens.append(("op", "!"))
                continue
        if ci and kind == "op" and text == "=":
            tokens.append(("op", "=="))
            continue
        if ci and kind == "op" and text == "/=":
            tokens.append(("op", "!="))
            continue
        tokens.append((kind, text))
    return tokens


class _Parser:
    def __init__(self, tokens: list[tuple[str, str]], env: Mapping[str, int], ci: bool) -> None:
        self._toks = tokens
        self._env = {vhdl_name(k): v for k, v in env.items()} if ci else env
        self._ci = ci
        self._i = 0

    def _peek(self) -> tuple[str, str] | None:
        return self._toks[self._i] if self._i < len(self._toks) else None

    def _eat(self, op: str) -> bool:
        tok = self._peek()
        if tok == ("op", op):
            self._i += 1
            return True
        return False

    def parse(self) -> int | None:
        val = self._ternary()
        return val if val is not None and self._i == len(self._toks) else None

    def _ternary(self) -> int | None:
        cond = self._or()
        if cond is None or not self._eat("?"):
            return cond
        t_val = self._ternary()
        if t_val is None or not self._eat(":"):
            return None
        f_val = self._ternary()
        if f_val is None:
            return None
        return t_val if cond else f_val

    def _or(self) -> int | None:
        val = self._and()
        while val is not None and self._eat("||"):
            rhs = self._and()
            if rhs is None:
                return None
            val = int(bool(val) or bool(rhs))
        return val

    def _and(self) -> int | None:
        val = self._bitor()
        while val is not None and self._eat("&&"):
            rhs = self._bitor()
            if rhs is None:
                return None
            val = int(bool(val) and bool(rhs))
        return val

    def _bitor(self) -> int | None:
        val = self._bitxor()
        while val is not None and self._eat("|"):
            rhs = self._bitxor()
            if rhs is None:
                return None
            val |= rhs
        return val

    def _bitxor(self) -> int | None:
        val = self._bitand()
        while val is not None and self._eat("^"):
            rhs = self._bitand()
            if rhs is None:
                return None
            val ^= rhs
        return val

    def _bitand(self) -> int | None:
        val = self._eq()
        while val is not None and self._eat("&"):
            rhs = self._eq()
            if rhs is None:
                return None
            val &= rhs
        return val

    def _eq(self) -> int | None:
        val = self._rel()
        while val is not None and (tok := self._peek()) in (("op", "=="), ("op", "!=")):
            self._i += 1
            rhs = self._rel()
            if rhs is None:
                return None
            val = int(val == rhs if tok[1] == "==" else val != rhs)
        return val

    def _rel(self) -> int | None:
        val = self._shift()
        while (
            val is not None
            and (tok := self._peek()) is not None
            and tok[0] == "op"
            and tok[1] in ("<", "<=", ">", ">=")
        ):
            op = tok[1]
            self._i += 1
            rhs = self._shift()
            if rhs is None:
                return None
            if op == "<":
                val = int(val < rhs)
            elif op == "<=":
                val = int(val <= rhs)
            elif op == ">":
                val = int(val > rhs)
            else:
                val = int(val >= rhs)
        return val

    def _shift(self) -> int | None:
        val = self._add()
        while val is not None and (tok := self._peek()) in (("op", "<<"), ("op", ">>")):
            op = tok[1]
            self._i += 1
            rhs = self._add()
            if rhs is None or not 0 <= rhs <= _MAX_SHIFT:
                return None
            val = val << rhs if op == "<<" else val >> rhs
        return val

    def _add(self) -> int | None:
        val = self._mul()
        while val is not None and (tok := self._peek()) in (("op", "+"), ("op", "-")):
            op = tok[1]
            self._i += 1
            rhs = self._mul()
            if rhs is None:
                return None
            val = val + rhs if op == "+" else val - rhs
        return val

    def _mul(self) -> int | None:
        val = self._pow()
        while val is not None and (tok := self._peek()) in (("op", "*"), ("op", "/"), ("op", "%")):
            op = tok[1]
            self._i += 1
            rhs = self._pow()
            if rhs is None:
                return None
            if op == "*":
                val *= rhs
            elif rhs == 0:
                return None
            elif op == "/":
                val = int(val / rhs)
            elif self._ci:
                val %= rhs
            else:  # with the sign of the first operand
                val -= rhs * int(val / rhs)
        return val

    def _pow(self) -> int | None:
        val = self._unary()
        if val is not None and self._eat("**"):
            exp = self._pow()
            if exp is None or not 0 <= exp <= _MAX_SHIFT:
                return None
            return int(val**exp)
        return val

    def _unary(self) -> int | None:
        tok = self._peek()
        if tok is not None and tok[0] == "op" and tok[1] in ("+", "-", "~", "!"):
            self._i += 1
            val = self._unary()
            if val is None:
                return None
            if tok[1] == "+":
                return val
            if tok[1] == "-":
                return -val
            if tok[1] == "~":
                return ~val
            return int(not val)
        return self._primary()

    def _primary(self) -> int | None:
        tok = self._peek()
        if tok is None:
            return None
        kind, text = tok
        if kind == "int":
            self._i += 1
            return int(text.replace("_", ""))
        if kind == "based":
            self._i += 1
            m = _BASED_RE.search(text)
            if m is None:
                return None
            return int(m.group(2).replace("_", ""), _BASES[m.group(1).lower()])
        if kind == "clog2":
            self._i += 1
            if not self._eat("("):
                return None
            arg = self._ternary()
            if arg is None or arg < 0 or not self._eat(")"):
                return None
            return 0 if arg <= 1 else (arg - 1).bit_length()
        if kind == "ident":
            self._i += 1
            key = vhdl_name(text) if self._ci else text
            return self._env.get(key)
        if self._eat("("):
            val = self._ternary()
            if val is None or not self._eat(")"):
                return None
            return val
        return None


def eval_const_int(
    expr: str, env: Mapping[str, int] | None = None, *, ci: bool = False
) -> int | None:
    """Evaluate constant integer expression *expr* in *env*, or ``None``."""
    if not expr or not expr.strip():
        return None
    tokens = _tokenize(based_literals(expr.strip()) if ci else expr.strip(), ci)
    if not tokens:
        return None
    return _Parser(tokens, dict(env or {}), ci).parse()


def may_wrap(expr: str, sized: bool) -> bool:
    """Whether *expr* may have another value than :func:`eval_const_int` gives, which
    counts in integers of any width: a literal that does not fit its size, or a sum,
    difference, product, shift or inversion of operands that are all narrower than 32
    bits (``1'b1 + 1'b1`` is 0). *sized*: some name in it may be such an operand."""
    found = _tokenize(expr, False) or []
    for kind, text in found:
        if kind == "based" and text[0] != "'":
            sized = True
            value = eval_const_int(text)
            if value is not None and value >> min(
                int(text.split("'")[0].replace("_", "")), 1 << 16
            ):
                return True
    ops = {text for kind, text in found if kind == "op"}
    if not sized or ops.isdisjoint({"+", "-", "*", "**", "<<", "~"}):
        return False
    wide = any(kind == "int" for kind, _text in found)
    return not wide or not ops.isdisjoint({"<", "<=", ">", ">=", "==", "!=", "<<", ">>", "?"})


def eval_loop_range(
    spec: Sequence[str], env: Mapping[str, int] | None = None, *, ci: bool = False
) -> tuple[int, int] | None:
    """Evaluate a symbolic loop bound ``[a_expr, op, b_expr, dir]`` in *env*
    into ``(lo, hi)``, or ``None`` when unknown or empty."""
    if len(spec) != 4:
        return None
    a = eval_const_int(spec[0], env, ci=ci)
    b = eval_const_int(spec[2], env, ci=ci)
    if a is None or b is None:
        return None
    op, direction = spec[1], spec[3]
    if direction == "+" and op in ("<", "<="):
        lo, hi = a, b - 1 if op == "<" else b
    elif direction == "-" and op in (">", ">="):
        lo, hi = b + 1 if op == ">" else b, a
    else:
        return None
    return (lo, hi) if lo <= hi else None


def split_array_dims(dims: object) -> list[str] | None:
    """Split an ``array`` attr string like ``[N-1:0][3:0]`` into its bracket
    contents (``["N-1:0", "3:0"]``), or ``None`` if malformed / empty."""
    text = str(dims or "").strip()
    if not text:
        return None
    out: list[str] = []
    depth = 0
    start = -1
    for i, ch in enumerate(text):
        if ch == "[":
            if depth == 0:
                start = i + 1
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth < 0:
                return None
            if depth == 0:
                out.append(text[start:i])
                start = -1
        elif depth == 0 and not ch.isspace():
            return None
    return out if depth == 0 and out else None


def _split_colon(text: str) -> tuple[str, str] | None:
    """Split a dimension ``msb:lsb`` at a top-level ``:`` (not inside ``()``
    or ``?:``), or ``None`` if there is no top-level range colon."""
    paren = 0
    ternary = 0
    for i, ch in enumerate(text):
        if ch == "(":
            paren += 1
        elif ch == ")":
            paren -= 1
        elif ch == "?" and paren == 0:
            ternary += 1
        elif ch == ":" and paren == 0:
            if ternary > 0:
                ternary -= 1
            else:
                return text[:i], text[i + 1 :]
    return None


def parse_array_dims(
    dims: object, env: Mapping[str, int] | None = None, *, ci: bool = False
) -> list[tuple[int, int] | None] | None:
    """Resolve each dimension of an instance array ``array`` attr in *env* to
    ``(lo, hi)`` (or ``None`` for a dimension whose value is unknown).
    Returns ``None`` when *dims* is empty or malformed."""
    parts = split_array_dims(dims)
    if parts is None:
        return None
    out: list[tuple[int, int] | None] = []
    for part in parts:
        split = _split_colon(part)
        if split is not None:
            a = eval_const_int(split[0], env, ci=ci)
            b = eval_const_int(split[1], env, ci=ci)
            out.append((min(a, b), max(a, b)) if a is not None and b is not None else None)
        else:
            size = eval_const_int(part, env, ci=ci)
            out.append((0, size - 1) if size is not None and size > 0 else None)
    return out


_SV_TYPE_MODIFIERS = frozenset(
    {
        "input",
        "output",
        "inout",
        "ref",
        "wire",
        "tri",
        "wand",
        "wor",
        "uwire",
        "tri0",
        "tri1",
        "trireg",
        "supply0",
        "supply1",
        "var",
        "signed",
        "unsigned",
        "const",
        "automatic",
        "static",
    }
)
_SV_BASE_WIDTHS = {
    "": 1,
    "logic": 1,
    "reg": 1,
    "bit": 1,
    "byte": 8,
    "shortint": 16,
    "int": 32,
    "integer": 32,
    "longint": 64,
}


def array_element_count(ranges: Sequence[tuple[int, int] | None] | None) -> int | None:
    """Total number of elements in an instance array whose dimension ranges are
    all known, or ``None`` when empty or any dimension is unknown (#369)."""
    if not ranges:
        return None
    total = 1
    for rng in ranges:
        if rng is None:
            return None
        total *= rng[1] - rng[0] + 1
    return total


def sv_type_width(
    type_text: object,
    env: Mapping[str, int] | None = None,
    unpacked: object = None,
) -> int | None:
    """Bit width of a SystemVerilog PORT or SIGNAL from its ``type_text`` and
    optional ``unpacked_dims`` (#369), evaluated in *env*. Returns ``None`` for
    user-defined / opaque types or unknown dimension expressions."""
    text = str(type_text or "").strip()
    # Split off any trailing/inline bracket dimensions from the type prefix.
    idx = text.find("[")
    prefix = text[:idx].strip() if idx >= 0 else text
    packed = text[idx:].strip() if idx >= 0 else ""
    tokens = [tok for tok in prefix.split() if tok not in _SV_TYPE_MODIFIERS]
    if len(tokens) > 1:
        return None
    base = tokens[0] if tokens else ""
    width = _SV_BASE_WIDTHS.get(base)
    if width is None:
        return None
    for dim_text in (packed, str(unpacked or "").strip()):
        if not dim_text:
            continue
        dims = parse_array_dims(dim_text, env, ci=False)
        count = array_element_count(dims)
        if count is None:
            return None
        width *= count
    return width
