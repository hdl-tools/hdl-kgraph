"""Which conditionals a file must resolve to their selected branch (#440).

With no defines, every branch of a conditional on an undefined name is kept.
When that text does not parse, the branches a compile without defines selects
may (#408), but reading *every* conditional of the file that way also drops
the alternatives of the ones that parse. :func:`resolve` looks for a small set
of conditionals to resolve instead, and leaves the others their branches:

1. Parse the text with every conditional resolved, as before. It shows which
   errors a choice of branches avoids; if none, the search ends here.
2. Guess: resolve the conditionals with a branch that opens or closes a design
   unit it should not, else those at or just before an avoidable error. Look
   again at what is left, up to :data:`_MAX_GUESSES` times, then go on with the
   text of step 1 (or, if that adds errors, with one suspect after the other).
3. Give back the ones that need not be resolved, first in groups (halves of a
   long list, conditionals on one condition, which may belong together), then
   one by one.

:mod:`.reparse` judges each text. It has to improve on the both-branches text
(#441) and, where the text of step 1 does too, be as good as that one: the
result is never worse than resolving every conditional, only finer. The search
expands and parses the file at most :data:`MAX_EXTRA_READINGS` times, whatever
its size; when that runs out, the best text so far stays, so a conditional may
then be resolved that need not be.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from itertools import pairwise

from hdl_kgraph.parser import reparse
from hdl_kgraph.parser.base import FileIR
from hdl_kgraph.parser.preprocessor import Conditional, PreprocessedFile
from hdl_kgraph.parser.sv_normalize import TOKEN_RE
from hdl_kgraph.schema import NodeKind

#: In the warning of every file that :func:`resolve` ran for, whatever it chose.
NOTE = "both-branches text does not parse ("
#: How often one file is expanded and parsed again, at most.
MAX_EXTRA_READINGS = 8
#: How many of them guess at the conditionals before starting from all of them.
_MAX_GUESSES = 2
#: How many conditionals, and signals of each, the warning names.
MAX_NAMED = 3
_SIGNALS = frozenset({NodeKind.SIGNAL, NodeKind.PORT})


@dataclass(frozen=True)
class Reading:
    """One text of a file and its parse."""

    pp: PreprocessedFile
    ir: FileIR


@dataclass
class Fallback:
    """The result of :func:`resolve`."""

    reading: Reading | None = None  # the text to use; None: the both-branches one
    conditionals: Sequence[Conditional] = ()  # those it resolves, in source order
    rejected: str = ""  # why the both-branches text stays
    #: Every text that was looked at: the result depends on what they read.
    expanded: list[PreprocessedFile] = field(default_factory=list)


#: Expands the file with the given conditionals resolved; None is all of them.
Expand = Callable[[Sequence[Conditional] | None], PreprocessedFile]
Parse = Callable[[PreprocessedFile], FileIR]


def resolve(both: Reading, expand: Expand, parse: Parse) -> Fallback:
    """Find the text to use for a file whose *both*-branches text does not
    parse."""
    return _Search(both, expand, parse).run()


class _Search:
    def __init__(self, both: Reading, expand: Expand, parse: Parse) -> None:
        self.both = both
        self.expand = expand
        self.parse = parse
        self.result = Fallback()
        self.left = MAX_EXTRA_READINGS
        self.readings = [both]
        self.tried: set[frozenset[Conditional]] = {frozenset()}
        # Outer conditionals before the ones inside them.
        self.conditionals = _unique(c for _, _, c in sorted(both.pp.alternatives))

    def run(self) -> Fallback:
        result = self.result
        try:
            whole = self.read(None)
        except Exception as exc:  # noqa: BLE001 — keep the both-branches result
            result.rejected = f"{type(exc).__name__}: {exc}"
            return result
        self.whole = whole
        result.rejected = self.rejection(whole, self.both)
        if not result.rejected:
            result.reading, result.conditionals = whole, self.resolved(whole)
        if len(self.conditionals) < 2 or not self.worth_a_search():
            return result
        found = self.guess()
        if found is not None:
            result.reading, result.conditionals = self.give_back(found)
            result.rejected = ""
        return result

    # -- the steps ---------------------------------------------------------------

    def worth_a_search(self) -> bool:
        """Whether resolving only some conditionals may help. If resolving all
        of them avoids no error, or has as many and none new, the errors are
        in shared code, where no choice of branches avoids them."""
        if not self.result.rejected:
            return True
        whole, both = self.whole, self.both
        return bool(self.avoidable(both)) and bool(
            whole.ir.parse_error_count < both.ir.parse_error_count
            or reparse.new_error(whole.ir, whole.pp.line_map, both.ir, both.pp.line_map)
        )

    def guess(self) -> Reading | None:
        """Resolve suspects until the text is as good as it gets."""
        best: Reading | None = None
        last: Reading | None = self.both
        chosen: list[Conditional] = []
        for _ in range(_MAX_GUESSES):
            suspects = next(filter(None, self.suspects(last, chosen)), []) if last else []
            if not suspects:
                break
            chosen += suspects
            last = self.attempt(chosen)
            if last is not None and self.improves(last, best):
                best = last
                if not self.result.rejected or not self.avoidable(last):
                    return best
        if best is not None:
            return best
        return self.one_by_one() if self.result.rejected else self.whole

    def one_by_one(self) -> Reading | None:
        """Resolve the suspects that improve the text on their own, where
        resolving others adds errors."""
        best: Reading | None = None
        chosen: list[Conditional] = []
        for conditional in _unique(c for found in self.suspects(self.both) for c in found):
            reading = self.attempt([*chosen, conditional])
            if reading is not None and self.improves(reading, best):
                best = reading
                chosen.append(conditional)
        return best

    def give_back(self, best: Reading) -> tuple[Reading, list[Conditional]]:
        """Leave as many of the conditionals *best* resolves their branches as
        the text allows."""
        resolved = self.resolved(best)
        for group in _groups(resolved, self.both.pp.structural_conditionals, self.left):
            rest = [c for c in resolved if c not in group]
            if not rest or len(rest) == len(resolved):
                continue
            reading = self.attempt(rest)
            if reading is not None and self.improves(reading) and _as_good_as(reading, best):
                best, resolved = reading, self.resolved(reading)
        return best, resolved

    # -- one text ----------------------------------------------------------------

    def attempt(self, conditionals: Sequence[Conditional]) -> Reading | None:
        """The text with *conditionals* resolved; None if it was tried before,
        the limit is reached, or reading it fails."""
        key = frozenset(conditionals)
        if key in self.tried or not self.left:
            return None
        self.tried.add(key)
        try:
            return self.read(conditionals)
        except Exception:  # noqa: BLE001 — a text that cannot be read is no better
            return None

    def read(self, conditionals: Sequence[Conditional] | None) -> Reading:
        self.left -= 1
        pp = self.expand(conditionals)
        self.result.expanded.append(pp)
        for known in self.readings:
            if (
                known.pp.text == pp.text
                and known.pp.line_map == pp.line_map
                # Not compared by the line map; node ids depend on it (#435).
                and [o.columns for o in known.pp.line_map] == [o.columns for o in pp.line_map]
            ):
                return Reading(pp, known.ir)
        reading = Reading(pp, self.parse(pp))
        self.readings.append(reading)
        return reading

    def improves(self, new: Reading, best: Reading | None = None) -> bool:
        """Whether *new* improves on the both-branches text, and on *best* or
        what resolving every conditional gives."""
        if self.rejection(new, best or self.both):
            return False
        return bool(self.result.rejected) or _as_good_as(new, self.whole)

    def rejection(self, new: Reading, old: Reading) -> str:
        return reparse.rejection(new.ir, new.pp.line_map, old.ir, old.pp.line_map)

    def avoidable(self, reading: Reading) -> list[tuple[int, int]]:
        whole = self.whole
        return reparse.avoidable_errors(
            reading.ir, reading.pp.line_map, whole.ir, whole.pp.line_map
        )

    def resolved(self, reading: Reading) -> list[Conditional]:
        """The conditionals *reading* resolves, without those in a branch that
        this drops."""
        reached = set(reading.pp.resolved_conditionals)
        return [c for c in self.conditionals if c in reached]

    def suspects(
        self, reading: Reading, chosen: Sequence[Conditional] = ()
    ) -> Iterator[list[Conditional]]:
        """The conditionals left in *reading* that may break it: those a
        design unit crosses, then those its avoidable errors point to."""
        known = set(self.conditionals) - set(chosen)
        yield [c for c in _unique(reading.pp.structural_conditionals) if c in known]
        places = sorted(p for p in reading.pp.alternatives if p[2] in known)
        found: list[Conditional] = []
        for first, last in self.avoidable(reading):
            found += [c for start, end, c in places if start <= last and end >= first]
            before = [(end, start, c) for start, end, c in places if end < first]
            if before:
                found.append(max(before)[2])
        yield _unique(found)


def dropped_signals(
    both: PreprocessedFile, irs: Iterable[FileIR], conditionals: Sequence[Conditional]
) -> str:
    """The signals and ports of the file that the skipped branches of *conditionals*
    name in the text of *both*, per conditional; no constants (#737)."""
    signals = {n.name for ir in irs for n in ir.nodes if n.kind in _SIGNALS}
    lines = both.text.split("\n")
    found: list[str] = []
    for conditional in conditionals:
        rows = {
            row
            for first, last, at in both.alternatives
            if at == conditional
            for row in range(first, min(last + 1, len(lines)))
            if both.line_map[row].ambiguous
        }
        text = "\n".join(lines[row] for row in sorted(rows))
        words = [m[0] for m in TOKEN_RE.finditer(text) if not m["blank"]]
        # Not the port that a connection names (``.c(ck)``), nor a member.
        read = (w for before, w in pairwise(["", *words]) if before != "." and w in signals)
        names = list(dict.fromkeys(read))
        if names:
            more = f" and {len(names) - MAX_NAMED} more" if len(names) > MAX_NAMED else ""
            file, line, directive = conditional
            found.append(f"{', '.join(names[:MAX_NAMED])}{more} ({directive} at {file}:{line})")
    if len(found) > MAX_NAMED:
        found = [*found[:MAX_NAMED], f"and in {len(found) - MAX_NAMED} more"]
    return ", ".join(found)


def _as_good_as(new: Reading, old: Reading) -> bool:
    return reparse.as_good_as(new.ir, new.pp.line_map, old.ir, old.pp.line_map)


def _groups(
    resolved: Sequence[Conditional], structural: Sequence[Conditional], left: int
) -> Iterator[set[Conditional]]:
    """The groups to give back, in order. Of two conditionals that break the
    text only together, the first one tried is given back."""
    size = len(resolved) // 2
    while len(resolved) > left and size > 1:
        for start in range(0, len(resolved), size):
            yield set(resolved[start : start + size])
        size //= 2
    conditions = [directive.partition(" ")[2] for _, _, directive in resolved]
    for condition in dict.fromkeys(conditions):
        if conditions.count(condition) > 1:
            yield {c for c, own in zip(resolved, conditions, strict=True) if own == condition}
    for conditional in sorted(resolved, key=lambda c: c in structural):
        yield {conditional}
    for conditional in resolved:
        yield set(resolved) - {conditional}


def _unique(conditionals: Iterable[Conditional]) -> list[Conditional]:
    return list(dict.fromkeys(conditionals))
