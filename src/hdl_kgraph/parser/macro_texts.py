"""Which texts of a macro the compiles of a source have (#771).

A build without defines reads both branches of a conditional, and a use of a macro
stands for the text that a compile without defines has (#511). Another compile may have
another one, whichever branch the compile without defines takes::

    `define IDX 0
    `ifndef S
    `define IDX 1       // what the graph has: a compile with S reads v[0]
    `endif
    ... v[`IDX]

:class:`MacroTexts` keeps, for each macro that a conditional sets, the texts that it may
have, each with the tests of the branches that set it. A use looks for one that differs
from its own text and that a compile which reads the code there can have.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hdl_kgraph.parser.preprocessor import MacroDef

#: Tests, as ``(condition, holds)``, sorted.
Tests = tuple[tuple[str, bool], ...]
#: What a macro is where *Tests* hold, unless a later one of its list says otherwise:
#: its definition, or None if it has none.
Text = tuple[Tests, "MacroDef | None"]

#: In the place of a test that says nothing any more, as what it tests has changed since.
#: Its text may hold or not, wherever the use is.
LOST = ("?", True)
#: A test that never holds, around code that no compile reads.
NEVER = ("", True)
#: More texts of one macro than this are not told apart by their conditions.
_MOST = 8


class MacroTexts:
    """The macros that may have more than one text. *names* finds the macros that a
    condition names."""

    def __init__(self, names: Callable[[str], Iterable[str]]) -> None:
        self._names = names
        #: In the order in which the source sets them; the first is the one from before.
        self.known: dict[str, tuple[Text, ...]] = {}
        self._tested: set[str] = set()  # the macros that their conditions name
        # The places in *known* of what the last change of a macro set.
        self._last: dict[str, frozenset[int]] = {}

    def copy(self) -> MacroTexts:
        texts = MacroTexts(self._names)
        texts.restore(self.known)
        return texts

    def restore(self, known: Mapping[str, tuple[Text, ...]]) -> None:
        self.known = dict(known)
        self._tested = {
            macro
            for texts in self.known.values()
            for tests, _ in texts
            for test, _ in tests
            for macro in self._names(test)
        }
        self._last = {}

    def change(
        self,
        name: str,
        macro: MacroDef | None,
        before: MacroDef | None,
        where: Tests | None,
        again: bool,
    ) -> None:
        """*name* is *macro* now, *where* these tests hold (None: in every compile).
        *before* is what the compile without defines had. *again*: the last change of
        *name* was in the same branch."""
        if where != (NEVER,):
            self._change(name, macro, before, where, again)
            self._forget({name})

    def change_all(
        self,
        changes: Mapping[str, MacroDef | None],
        before: Mapping[str, MacroDef],
        where: Tests | None,
        options: Iterable[str],
    ) -> None:
        """An `` `undefineall ``: it makes *changes*, and no macro but the *options* of
        the command line has a text any more."""
        if where == (NEVER,):
            return
        names = sorted({*changes, *self.known} - (set(options) - changes.keys()))
        for name in names:
            self._change(name, changes.get(name), before.get(name), where, False)
        self._forget(set(names))

    def _change(
        self,
        name: str,
        macro: MacroDef | None,
        before: MacroDef | None,
        where: Tests | None,
        again: bool,
    ) -> None:
        last = self._last.pop(name, None)
        if where is None:
            self.known.pop(name, None)
            return
        known = self.known.get(name, (((), before),))
        if again and last is not None:
            found = [(t, macro if i in last else m, i in last) for i, (t, m) in enumerate(known)]
        else:
            found = _shown(_changed(known, name, macro, where))
        self._keep(name, found)

    def _keep(self, name: str, found: list[tuple[Tests, MacroDef | None, bool]]) -> None:
        distinct = {_text(macro): macro for _, macro, _ in found}
        if len(distinct) == 1:
            self.known.pop(name, None)
            return
        if len(found) > _MOST:
            self.known[name] = tuple(((LOST,), macro) for macro in list(distinct.values())[:_MOST])
            return
        self.known[name] = tuple((tests, macro) for tests, macro, _ in found)
        self._last[name] = frozenset(i for i, (_, _, new) in enumerate(found) if new)
        self._tested.update(
            n for tests, _, _ in found for test, _ in tests for n in self._names(test)
        )

    def _forget(self, names: set[str]) -> None:
        """*names* change: a condition that names one is not the one it was."""
        names = names & self._tested
        if names:
            self._tested -= names
            for macro, texts in self.known.items():
                self.known[macro] = tuple(
                    (
                        _sorted(t if names.isdisjoint(self._names(t[0])) else LOST for t in tests),
                        text,
                    )
                    for tests, text in texts
                )

    def others(
        self, name: str, macro: MacroDef | None, plain: MacroDef | None, where: Tests | None
    ) -> Iterator[tuple[str, MacroDef]]:
        """The texts of *name* other than *macro* that a compile can have which reads code
        *where* these tests hold, each with the compiles that have it. *plain* is what the
        compile without defines has."""
        if where == (NEVER,):
            return
        held = {test: holds for test, holds in where or () if (test, holds) != LOST}
        later: list[Tests] = []
        for tests, text in reversed(self.known.get(name, (((), plain),))):
            if text is not None and _text(text) != _text(macro) and _possible(tests, held, later):
                yield _compiles(tests, held, later), text
            if LOST not in tests:
                later.append(tests)


def _text(macro: MacroDef | None) -> tuple[str, str] | None:
    return None if macro is None else (repr(macro.params), macro.body)


def _compiles(tests: Tests, held: Mapping[str, bool], later: list[Tests]) -> str:
    """The compiles where *tests* hold beside *held*, and none of *later*, in words:
    ``with FPGA``."""
    found = [test for test in tests if test[0] not in held] or list(tests)
    held = {**held, **dict(tests)}
    for others in later:
        if any(held.get(test, holds) != holds for test, holds in others):
            continue
        free = [test for test in others if test[0] not in held]
        if len(free) != 1:
            return "in another build"
        found.append((free[0][0], not free[0][1]))
    found = list(dict.fromkeys(found))
    if not found or LOST in found:
        return "in another build"
    return " and ".join(f"{'with' if holds else 'without'} {test}" for test, holds in found)


def _sorted(tests: Iterable[tuple[str, bool]]) -> Tests:
    return tuple(sorted(set(tests)))


def _changed(
    known: tuple[Text, ...], name: str, macro: MacroDef | None, where: Tests
) -> list[tuple[Tests, MacroDef | None, bool]]:
    """*known* with the change; True for what is new."""
    found = [(tests, text, False) for tests, text in known]
    own = {holds for test, holds in where if test == name}
    if not own:
        return [*found, (where, macro, True)]
    # Behind `ifdef or `ifndef of the macro itself: the change is for those compiles
    # only that have, or do not have, a definition of it.
    rest = [test for test in where if test[0] != name]
    result = []
    for place, (tests, text, new) in enumerate(found):
        result.append((tests, text, new))
        if (text is not None) in own:
            result.append((_sorted((*tests, *rest)), macro, True))
        elif place == 0 and text is None:  # or one that the command line gives
            result.append((_sorted((*rest, LOST)), macro, True))
    return result


def _shown(
    found: list[tuple[Tests, MacroDef | None, bool]],
) -> list[tuple[Tests, MacroDef | None, bool]]:
    """*found* without what a later one replaces wherever it holds."""
    kept: list[tuple[Tests, MacroDef | None, bool]] = []
    for tests, macro, new in reversed(found):
        if not any(LOST not in later and set(later) <= set(tests) for later, _, _ in kept):
            kept.append((tests, macro, new))
    return kept[::-1]


def _possible(tests: Tests, held: Mapping[str, bool], later: list[Tests]) -> bool:
    """Whether *tests* can hold with *held*, and none of *later* with them."""
    held = dict(held)
    for test, holds in tests:
        if test != LOST[0] and held.setdefault(test, holds) != holds:
            return False
    for at, others in enumerate(later):
        if any(held.get(test, holds) != holds for test, holds in others):
            continue
        free = [test for test in others if test[0] not in held]
        return any(
            _possible((*free[:n], (test, not holds)), held, later[at + 1 :])
            for n, (test, holds) in enumerate(free)
        )
    return True
