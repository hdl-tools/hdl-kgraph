"""Port connections whose actual is an expression (#520).

``cap u (.d(~a_q))`` puts logic between ``a_q`` and the port, as ``assign t =
~a_q;`` and ``.d(t)`` would. So such a connection is run as one combinational
process of its own in the clock and the reset-domain-crossing view: from every
net the expression reads to the port, for an output (``.q({x, y})``) from the
port to every net the expression names. The parser records with the connection
what it records for the assign (``expr_facts``: a plain copy or logic, run-time
indexes, the one element read of a net, what a tied select drops), so a
synchronizer behind it is judged as with the assign. Without these facts (VHDL,
whose assignments have none either, or a stale IR) the process only carries
domains, and nothing behind it counts as synchronized. Only a VHDL select
(``d => q(1)``) has them: the linker can tell that it copies (#574).

The process has no node in the graph. Its id starts with that of the instance,
which :func:`clocks.base_id` gives, so a reported ``via`` names the instance.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from typing import Any

from hdl_kgraph.graph.synchronizers import ProcFacts, proc_facts_from
from hdl_kgraph.names import is_extended, vhdl_name

#: A name behind a dot: a member (``rec.valid``), whatever net has that name.
_MEMBER_RE = re.compile(r"\.\s*[A-Za-z]\w*")
_NAME_RE = re.compile(r"[A-Za-z_]\w*")

#: Separates the parts of a connection's process id; the first is the instance.
EXPR_SEP = "\x1c"

#: One derived READS / DRIVES edge of an expression, per port it may be of:
#: ``(instance, port id, port name, net id, net name, confidence, outward,
#: expression)``; *outward* for a DRIVES edge.
ExpressionRow = tuple[str, str, str, str, str, float, bool, str]


@dataclass(frozen=True)
class PortExpression:
    """One expression on one port, *nets* as ``(id, confidence)``: the ones it
    reads or, when *outward*, drives; *index* are those it only selects with.
    *meanings* are the nets of each name in it that means several, by the compile
    (#476)."""

    inst: str
    formal: str
    expr: str
    outward: bool
    nets: tuple[tuple[str, float], ...]
    index: tuple[tuple[str, float], ...]
    facts: ProcFacts | None
    meanings: tuple[frozenset[str], ...] = ()

    def only(self, has: Callable[[str], bool]) -> PortExpression | None:
        """It with the nets for which *has* holds; None where a name has none left,
        as the compile connects something else then."""
        gone = {net for net, _conf in (*self.nets, *self.index) if not has(net)}
        if not gone:
            return self
        if any(held <= gone for held in self.meanings) or not gone <= frozenset().union(
            *self.meanings
        ):
            return None
        nets = tuple(n for n in self.nets if n[0] not in gone)
        return replace(self, nets=nets, index=tuple(n for n in self.index if n[0] not in gone))


@dataclass(frozen=True)
class ExpressionLink:
    """A :class:`PortExpression` in one instance context, as the process
    *id* with its *reads* and *drives* ``(net id, confidence)``."""

    id: str
    reads: tuple[tuple[str, float], ...]
    drives: tuple[tuple[str, float], ...]
    facts: ProcFacts | None


def is_expression(expr: str, net_name: str, vhdl: str) -> bool:
    """Whether the actual *expr* is more than the net *net_name* alone (*vhdl*:
    :func:`~hdl_kgraph.parser.base.vhdl_name` of it)."""
    return expr != net_name and vhdl != net_name


def port_expressions(
    rows: Iterable[ExpressionRow], recorded: dict[tuple[str, str], dict[str, Any]]
) -> list[PortExpression]:
    """The expressions of *rows*, sorted; *recorded* are the ``expr_facts`` per
    ``(instance, expression)``, with the ``cut`` of the instance. Shared by both builders.

    With facts only the names they list count: the linker's edges come from
    the words of the text, among them a member's (``s.valid``). Without them a
    word that only follows a dot is taken for a member, and an undeclared name
    an output seems to drive (a VHDL conversion function, a loop variable) is
    left out: it would join what has nothing in common."""
    found: dict[tuple[str, str, bool, str], dict[str, tuple[str, float]]] = defaultdict(dict)
    ports: dict[str, str] = {}
    for inst, formal, port, net, name, conf, outward, expr in rows:
        nets = found[inst, formal, outward, expr]
        nets[net] = (name, max(conf, nets.get(net, (name, conf))[1]))
        ports[formal] = port
    out: list[PortExpression] = []
    for (inst, formal, outward, expr), nets in sorted(found.items()):
        facts = recorded.get((inst, expr))
        if facts is None:
            words = {vhdl_name(word) for word in _NAME_RE.findall(_MEMBER_RE.sub(" ", expr))}
            named = {
                net
                for net, (name, _conf) in nets.items()
                if (vhdl_name(name) in words or is_extended(name))
                and not (outward and net.startswith("unresolved:"))
            }
            data, index = named, set()
        else:
            data = {n for n, (name, _c) in nets.items() if name in facts["data"]}
            index = {n for n, (name, _c) in nets.items() if name in facts["index"]}
        if data or (index and not outward):
            by_name: dict[str, set[str]] = defaultdict(set)
            for net in data | index:
                by_name[nets[net][0]].add(net)
            out.append(
                PortExpression(
                    inst,
                    formal,
                    expr,
                    outward,
                    tuple(sorted((n, nets[n][1]) for n in data)),
                    tuple(sorted((n, nets[n][1]) for n in index - data)),
                    None if facts is None else _process_facts(facts, ports[formal], outward, expr),
                    tuple(frozenset(held) for held in by_name.values() if len(held) > 1),
                )
            )
    return out


def _process_facts(facts: dict[str, Any], port: str, outward: bool, expr: str) -> ProcFacts:
    """What the assign of *expr* that stands for the connection would record."""
    op, data, index = facts.get("op"), facts["data"], facts["index"]
    parts = facts.get("parts")
    expr = facts.get("text", expr)  # of VHDL, as SystemVerilog writes it
    assigns = [[name, op, [port], index] for name in data] if outward else [[port, op, data, index]]
    return proc_facts_from(
        "systemverilog",
        {
            "cut": facts.get("cut"),  # of the instance (#664)
            "assigns": None if op is None else assigns,
            "copies": [[expr, port] if outward else [port, expr]],
            "elements": {} if outward else facts.get("elements"),
            "select_drops": () if outward else facts.get("select_drops"),
            "parts": {"w": parts["r"]} if outward and parts else parts,
        },
    )


def expression_links(
    expressions: Iterable[PortExpression],
    place: Callable[[str, str, str], list[tuple[str, str]]],
    is_clock: Callable[[str], bool],
) -> list[ExpressionLink]:
    """*expressions* per instance context. *place* gives, for an instance, a
    port and a net, the copies of the two in each context, always in the same
    order. A connection to a clock port (*is_clock*) is left out, as is a clock
    an output drives: a gated clock keeps its own domain (#224)."""
    out: list[ExpressionLink] = []
    for e in expressions:
        each = [*e.nets, *e.index]
        columns = [place(e.inst, e.formal, net) for net, _conf in each]
        found = sorted({tuple(column[k] for column in columns) for k in range(len(columns[0]))})
        for k, pairs in enumerate(found):
            formal = pairs[0][0]
            nets = tuple((net, conf) for (_f, net), (_n, conf) in zip(pairs, each, strict=True))
            if e.outward:
                driven = tuple(n for n in nets[: len(e.nets)] if not is_clock(n[0]))
                reads, drives = ((formal, 1.0), *nets[len(e.nets) :]), driven
            else:
                reads, drives = nets, () if is_clock(formal) else ((formal, 1.0),)
            if drives:
                side = "o" if e.outward else "i"
                link = EXPR_SEP.join((e.inst, formal, side, e.expr, str(k)))
                out.append(ExpressionLink(link, reads, drives, e.facts))
    return out
