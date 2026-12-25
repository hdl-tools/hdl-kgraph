"""#440: only the conditionals that break a file fall back to select mode.

With no defines, a file whose both-branches text does not parse was parsed
with *every* conditional resolved to the branch a compile without defines
selects (#408), so the ones that parse lost their 0.6 alternatives too, and
the node ids of the selected copies changed. Now the conditionals that break
the text are looked for (``parser/fallback.py``), the others keep every
branch, and the warning names the ones resolved and what went with them. The
result is never worse than resolving all of them, and a file is read again at
most ``MAX_EXTRA_READINGS`` times.
"""

from __future__ import annotations

import itertools
import re
import shutil
from collections.abc import Sequence
from pathlib import Path

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.parser import fallback, reparse
from hdl_kgraph.parser.base import FileIR
from hdl_kgraph.parser.fallback import MAX_EXTRA_READINGS, Reading
from hdl_kgraph.parser.preprocessor import (
    Conditional,
    LineOrigin,
    PreprocessedFile,
    Preprocessor,
)
from hdl_kgraph.pipeline import _parse_sv_task, default_db_path, run_build
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore

_DIR = "preproc_fallback"
_LEAF, _FAST = ("leaf", 0.8), ("fast_leaf", 0.6)


def _copy(fixtures_dir: Path, root: Path, *names: str) -> None:
    root.mkdir(exist_ok=True)
    for name in ("leaf.sv", "fast_leaf.sv", *names):
        shutil.copy(fixtures_dir / _DIR / name, root / name)
        if name == "spliced.sv":
            shutil.copy(fixtures_dir / _DIR / "spliced.svh", root / "spliced.svh")


def _instances(root: Path) -> dict[str, tuple[str, float]]:
    """Each instance (by the last part of its node id) -> module, confidence."""
    graph, _f, _m = SqliteStore(default_db_path(root)).load()
    return {
        u.partition("::instance:")[2]: (graph.nodes[v]["name"], d["confidence"])
        for u, v, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.INSTANTIATES
    }


def _but_signals(warning: str) -> str:
    """*warning* without the signals of the dropped branches (#737), which
    test_branch_in_statement.py covers."""
    return re.sub(r"crossings over signals of the skipped .*?; (?=pass the)", "", warning)


def _note(file: str, errors: str, conditionals: str, after: str = "") -> str:
    return (
        f"{file}: both-branches text does not parse ({errors}); parsed the branches a compile "
        f"without defines selects instead ({conditionals}); {after}pass the compile's defines "
        "(-D NAME or +define+NAME) to choose the branches"
    )


# design -> (instances, last warning); before, none had a 0.6 alternative.
_CASES = {
    "two_conditionals.sv": (
        {"top.u": _LEAF, "other.u_alt": _FAST, "other.u_alt@16": _LEAF},
        _note(
            "two_conditionals.sv",
            "1 error(s): two_conditionals.sv:9: syntax error near `endmodule`",
            "`ifdef TB_STUB at two_conditionals.sv:4",
        ),
    ),
    # Both name the same macro; the alternative header is dropped, and said so.
    "localparam.sv": (
        {"top.u": _LEAF},
        _note(
            "localparam.sv",
            "2 error(s): localparam.sv:14: syntax error near `u`",
            "`ifdef RING at localparam.sv:11",
            "dropped with the skipped branches: instance u at localparam.sv:12; ",
        ),
    ),
    # The second one has no design-unit keyword, only the error behind it.
    "two_broken.sv": (
        {"top.u": _LEAF, "middle.m": _FAST, "middle.m@16": _LEAF, "last.w": _LEAF},
        _note(
            "two_broken.sv",
            "2 error(s): two_broken.sv:9: syntax error near `endmodule`",
            "`ifdef TB_STUB at two_broken.sv:4, `ifdef SYNTHESIS at two_broken.sv:22",
        ),
    ),
    "together.sv": (
        {"top.u": _FAST, "top.u@15": _LEAF},
        _note(
            "together.sv",
            "1 error(s): together.sv:6: syntax error near `= 1'b0`",
            "`ifdef INIT_A at together.sv:5",
        ),
    ),
    "nested.sv": (
        {"top.v": _FAST, "top.u": _LEAF},
        _note(
            "nested.sv",
            "1 error(s): nested.sv:14: syntax error near `endmodule`",
            "`ifdef TB_STUB at nested.sv:6",
        ),
    ),
    "chain.sv": (
        {"top.u": _LEAF, "top.one": _FAST, "top.two": _FAST, "top.three": _LEAF},
        _note(
            "chain.sv",
            "1 error(s): chain.sv:18: syntax error near `endmodule`",
            "`ifdef FAST at chain.sv:4",
            "dropped with the skipped branches: instance u at chain.sv:5; ",
        ),
    ),
    "spliced.sv": (
        {
            "top.h": _FAST,
            "top.h@5": _LEAF,
            "top.r": _LEAF,
            "top.u": _FAST,
            "top.u@8": _LEAF,
        },
        _note(
            "spliced.sv",
            "2 error(s): spliced.svh:12: syntax error near `r`",
            "`ifdef RING at spliced.svh:9",
            "dropped with the skipped branches: instance r at spliced.svh:10; ",
        ),
    ),
    "macro_text.sv": (
        {"top.u": _LEAF, "other.v": _FAST, "other.v@23": _LEAF},
        _note(
            "macro_text.sv",
            "1 error(s): macro_text.sv:20: syntax error near `endmodule`",
            "`ifdef (TB && !GATES) at macro_text.sv:20",
        ),
    ),
    # Before, the warning named `ifdef FAST: the other keeps no code.
    "macro_value.sv": (
        {"top.u": _FAST, "top.u@10": _LEAF},
        _note(
            "macro_value.sv",
            "2 error(s): macro_value.sv:8: syntax error near `u`",
            "`ifdef GATES at macro_value.sv:2",
        ),
    ),
    # The two GATES conditionals are suspects too, but needed only together.
    "guard_pair.sv": (
        {"top.u": _LEAF},
        _note(
            "guard_pair.sv",
            "1 error(s): guard_pair.sv:18: syntax error near `endmodule`",
            "`ifdef TB_STUB at guard_pair.sv:13",
        ),
    ),
}


@pytest.mark.parametrize("design", _CASES, ids=lambda d: d.removesuffix(".sv"))
def test_only_the_conditionals_that_break_the_text_fall_back(
    tmp_path: Path, fixtures_dir: Path, design: str
) -> None:
    _copy(fixtures_dir, tmp_path, design)
    report = run_build(tmp_path)
    instances, warning = _CASES[design]
    assert _instances(tmp_path) == instances
    assert _but_signals(report.preproc_warnings[-1]) == warning
    assert report.parse_error_count == 0


def test_a_macro_text_that_a_skipped_branch_replaces_does_not_fall_back(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """Its text broke the parse until a use got the text a compile without
    defines has (#511)."""
    _copy(fixtures_dir, tmp_path, "macro_replaced.sv")
    report = run_build(tmp_path)
    assert (report.parse_error_count, report.preproc_warnings) == (0, [])
    assert _instances(tmp_path) == {"top.u": _FAST, "top.u@13": _LEAF}


def test_the_balanced_localparam_keeps_its_alternative(tmp_path: Path, fixtures_dir: Path) -> None:
    """The shape of the SoC's ``trng.sv``. Before: ``INSECURE`` only from the
    selected branch."""
    _copy(fixtures_dir, tmp_path, "localparam.sv")
    run_build(tmp_path)
    graph, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    assert {
        node: (data["line_span"][0], data["attrs"]["default"], data["attrs"].get("conditional"))
        for node, data in graph.nodes(data=True)
        if data["kind"] is NodeKind.PARAMETER
    } == {
        "localparam.sv::parameter:top.INSECURE": (5, "1'b0", True),
        "localparam.sv::parameter:top.INSECURE@7": (7, "1'b1", None),
    }


def test_the_pair_that_opens_and_closes_a_module_stays(tmp_path: Path, fixtures_dir: Path) -> None:
    _copy(fixtures_dir, tmp_path, "guard_pair.sv")
    run_build(tmp_path)
    graph, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    assert graph.nodes["guard_pair.sv::module:wrapper"]["attrs"]["conditional"] is True


def test_a_real_error_does_not_block_the_finer_fallback(tmp_path: Path, fixtures_dir: Path) -> None:
    """The errors no choice of branches avoids stay, wherever they are."""
    _copy(fixtures_dir, tmp_path, "two_broken.sv")
    with (tmp_path / "two_broken.sv").open("a") as file:
        file.write("module bad;\n  assign = ;\nendmodule\n")
    report = run_build(tmp_path)
    assert _instances(tmp_path) == _CASES["two_broken.sv"][0]
    assert report.file_error_details == {
        "two_broken.sv": ["two_broken.sv:32: syntax error near `assign =`"]
    }
    assert "; 1 error(s) remain: two_broken.sv:32: " in report.preproc_warnings[-1]


def test_one_of_two_stubs_falls_back_when_the_other_would_add_an_error(tmp_path: Path) -> None:
    """The first stub branch defines a macro that shared code uses. Resolving
    all, both stubs or the first adds an error (before: nothing fell back)."""
    (tmp_path / "top.sv").write_text(
        "module a;\n`ifdef S\n`define AND &\nendmodule\n`else\n  leaf u ();\nendmodule\n`endif\n"
        "module b;\n`ifdef S\nendmodule\n`else\n  leaf v ();\nendmodule\n`endif\n"
        "module c(input x, output y);\n  assign y = x `AND x;\nendmodule\n"
    )
    report = run_build(tmp_path)
    assert report.file_error_details == {"top.sv": ["top.sv:7: syntax error near `endmodule`"]}
    assert (
        "selects instead (`ifdef S at top.sv:10); 1 error(s) remain"
        in (report.preproc_warnings[-1])
    )


def test_the_macro_effects_stay_the_both_branches_ones(tmp_path: Path, fixtures_dir: Path) -> None:
    """As for a whole-file fallback: a later file sees the macros of the
    both-branches text, those of the resolved conditional included."""
    _copy(fixtures_dir, tmp_path, "two_conditionals.sv")
    top = tmp_path / "two_conditionals.sv"
    top.write_text(top.read_text().replace("  assign q = d;\n", "`define KIND leaf\n"))
    (tmp_path / "z.sv").write_text("module z;\n  `KIND k ();\nendmodule\n")
    run_build(tmp_path)
    assert _instances(tmp_path)["z.k"] == _LEAF
    assert _instances(tmp_path)["other.u_alt"] == _FAST


# -- the cost ----------------------------------------------------------------------


def _count(monkeypatch: pytest.MonkeyPatch, fail_at: int = 0) -> list[str]:
    parsed: list[str] = []

    def parse(relpath: str, text: str, line_map: list[LineOrigin]) -> FileIR:
        parsed.append(relpath)
        if parsed.count(relpath) == fail_at:
            raise RuntimeError("boom")
        return _parse_sv_task(relpath, text, line_map)

    monkeypatch.setattr("hdl_kgraph.pipeline._parse_sv_task", parse)
    return parsed


#: One balanced conditional, then one whose stub branch closes the module.
_BALANCED = "module m{0};\n`ifdef F{0}\n  fast u ();\n`else\n  leaf u ();\n`endif\nendmodule\n"
_STUB = "module s{0};\n`ifdef S{0}\nendmodule\n`else\n  leaf u ();\nendmodule\n`endif\n"
_ARGUMENTS = (
    "module p{0};\n  function automatic logic f(\n`ifdef P{0}\n  input logic a\n`else\n"
    "  input logic a,\n  input logic b\n`endif\n);\n    return a;\n  endfunction\nendmodule\n"
)


@pytest.mark.parametrize(
    ("text", "parses", "named"),
    [
        # Parses: not read again, however many conditionals it has.
        ("".join(_BALANCED.format(i) for i in range(20)), 1, None),
        # A real error in shared code: once, to see that no branch avoids it.
        ("".join(_BALANCED.format(i) for i in range(20)) + "module x;\n  assign = ;\n", 2, None),
        # One stub: all resolved, then only that one.
        (_STUB.format(0) + "".join(_BALANCED.format(i) for i in range(20)), 3, 1),
        # Each of twelve needs it: the limit, with the result of before (one of
        # the texts read is a known one, and not parsed again).
        ("".join(_STUB.format(i) for i in range(12)), MAX_EXTRA_READINGS, 12),
    ],
    ids=["parses", "real-error", "one-stub", "limit"],
)
def test_a_file_is_read_again_a_limited_number_of_times(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str, parses: int, named: int | None
) -> None:
    (tmp_path / "top.sv").write_text(text)
    parsed = _count(monkeypatch)
    report = run_build(tmp_path, options=BuildOptions(jobs=1))
    assert parsed.count("top.sv") == parses
    notes = [w for w in report.preproc_warnings if "selects instead (" in w]
    assert len(notes) == (named is not None)
    if named == 12:
        assert " and 9 more); " in notes[0]
        assert report.parse_error_count == 0


def test_far_from_the_error_the_conditionals_are_given_back_in_halves(tmp_path: Path) -> None:
    """The missing `end` is reported at the end of the module, 16 conditionals
    behind the one that opens the block. The search starts from all of them and
    ends at the limit, with the culprit and three more resolved."""
    both = "`ifdef F{0}\n  fast v{0} ();\n`else\n  leaf u{0} ();\n`endif\n"
    (tmp_path / "top.sv").write_text(
        "module top;\n`ifdef BAD\n  always_comb begin\n`endif\n"
        + "".join(both.format(i) for i in range(16))
        + "endmodule\n"
    )
    report = run_build(tmp_path)
    assert report.parse_error_count == 0
    assert (
        "(`ifdef BAD at top.sv:2, `ifdef F0 at top.sv:5, `ifdef F1 at top.sv:10 and 1 more); "
        "pass the compile's defines"
    ) in report.preproc_warnings[-1]
    assert {name for name in _instances(tmp_path) if ".v" in name} == {
        f"top.v{i}" for i in range(3, 16)
    }


def test_a_text_that_cannot_be_parsed_is_passed_over(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The third parse is the first with some conditionals only: when it
    crashes, resolving every conditional is still there."""
    _copy(fixtures_dir, tmp_path, "two_conditionals.sv")
    _count(monkeypatch, fail_at=3)
    report = run_build(tmp_path, options=BuildOptions(jobs=1))
    assert report.parse_error_count == 0
    assert _instances(tmp_path) == {"top.u": _LEAF, "other.u_alt": _LEAF}
    assert (
        "(`ifdef TB_STUB at two_conditionals.sv:4, `ifdef FAST at two_conditionals.sv:13); "
        "dropped with the skipped branches: instance u_alt at two_conditionals.sv:14; "
    ) in report.preproc_warnings[-1]


def test_the_result_is_the_same_with_parse_workers(tmp_path: Path, fixtures_dir: Path) -> None:
    serial, parallel = tmp_path / "serial", tmp_path / "parallel"
    for root in (serial, parallel):
        _copy(fixtures_dir, root, *_CASES)
    one = run_build(serial, options=BuildOptions(jobs=1))
    two = run_build(parallel, options=BuildOptions(jobs=2))
    assert one.preproc_warnings == two.preproc_warnings
    assert _instances(serial) == _instances(parallel)


# -- never worse than resolving every conditional ----------------------------------

_PARTS = {
    "balanced": _BALANCED,
    "stub": _STUB,
    "arguments": _ARGUMENTS,
    "error": "module e{0};\n  assign = ;\nendmodule\n",
    "header": "`ifdef H{0}\nmodule h{0}(input a);\n`else\nmodule h{0}(input b);\n`endif\n"
    "  leaf u ();\nendmodule\n",
    "macro": "`ifdef A{0}\n`define OP{0} &\n`endif\nmodule o{0}(input a, output q);\n"
    "  assign q = a `OP{0} a;\nendmodule\n",
}


@pytest.mark.parametrize("parts", itertools.combinations_with_replacement(_PARTS, 3), ids="-".join)
def test_never_worse_than_resolving_every_conditional(
    tmp_path: Path, parts: tuple[str, ...]
) -> None:
    path = tmp_path / "t.sv"
    path.write_text("".join(_PARTS[name].format(i) for i, name in enumerate(parts)))
    preprocessor = Preprocessor(base=tmp_path, branch_mode="both")
    pp = preprocessor.preprocess(path)
    macros = preprocessor.macros.before(pp)

    def expand(conditionals: Sequence[Conditional] | None) -> PreprocessedFile:
        return preprocessor.selecting(macros.copy(), conditionals).preprocess(path)

    def parse(text: PreprocessedFile) -> FileIR:
        return _parse_sv_task("t.sv", text.text, text.line_map)

    def better(new: Reading, old: Reading) -> bool:
        return not reparse.rejection(new.ir, new.pp.line_map, old.ir, old.pp.line_map)

    both = Reading(pp, parse(pp))
    if not both.ir.parse_error_count or not pp.ambiguous_conditionals:
        return  # no fallback
    every = expand(None)
    whole = Reading(every, parse(every))
    result = fallback.resolve(both, expand, parse)
    assert len(result.expanded) <= MAX_EXTRA_READINGS
    if result.reading is None:
        assert not better(whole, both)
        assert result.rejected
        return
    new = result.reading
    assert better(new, both)
    if better(whole, both):
        assert reparse.as_good_as(new.ir, new.pp.line_map, whole.ir, whole.pp.line_map)
    # What is resolved is what the parts call for: a stub, two headers or two
    # argument lists. A balanced part keeps both of its instances.
    breaking = {"stub": "S", "arguments": "P", "header": "H"}
    assert [directive for _, _, directive in result.conditionals] == [
        f"`ifdef {breaking[name]}{i}" for i, name in enumerate(parts) if name in breaking
    ]


def test_a_better_reading_has_all_the_other_has() -> None:
    """``as_good_as`` compares by name, outside the skipped branches."""
    lines = [LineOrigin("t.sv", n) for n in (1, 2)]

    def ir(text: str, line_map: list[LineOrigin] = lines) -> FileIR:
        return _parse_sv_task("t.sv", text, line_map)

    module = ir("module m;\nendmodule\n")
    assert reparse.as_good_as(module, lines, module, lines)
    assert not reparse.as_good_as(ir("module n;\nendmodule\n"), lines, module, lines)
    skipped = [LineOrigin("t.sv", 1, ambiguous=True), LineOrigin("t.sv", 2)]
    assert not reparse.as_good_as(ir("module m;\nendmodule\n", skipped), skipped, module, lines)
    broken = ir("module m;\n  assign = ; endmodule\n")
    assert not reparse.as_good_as(broken, lines, module, lines)
    elsewhere = ir("module m; assign = ;\nendmodule\n")
    assert not reparse.as_good_as(elsewhere, lines, broken, lines)
