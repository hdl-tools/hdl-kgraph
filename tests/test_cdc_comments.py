"""Comments between the tokens of an expression, and behind an attribute (#588).

The grammar puts a comment among the nodes of the code. `b ^ /* gray */ (b >> 1)` was no
gray code, and `(* ASYNC_REG = "TRUE" *) // first stage` no attribute of the next line.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.parser import systemverilog
from hdl_kgraph.parser.sv_normalize import blank_comments
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql, reset_summary_sql


def _entries(root: Path) -> list[dict[str, Any]]:
    """The crossings of the design in *root*. Both builders agree with the stored
    summary."""
    assert run_build(root).parse_error_count == 0
    store = SqliteStore(default_db_path(root))
    graph = store.load()[0]
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
        assert reset_summary_sql(conn) == summary.reset_summary(graph)
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    entries: list[dict[str, Any]] = payload["cdc_suspects"]
    return entries


@pytest.mark.parametrize(
    ("top", "kind", "evidence"),
    [
        ("gray_block", "gray", None),
        ("gray_line", "gray", None),
        ("attribute_line", "n_flop", "attribute"),
        ("attribute_block", "n_flop", "attribute"),
        ("element", "n_flop", None),
        ("shift", "n_flop", None),
    ],
)
def test_a_comment_is_no_operand(
    tmp_path: Path, fixtures_dir: Path, top: str, kind: str, evidence: str | None
) -> None:
    text = (fixtures_dir / "cdc_comments" / "top.sv").read_text()
    module = re.search(rf"module {top} .*?endmodule\n", text, re.DOTALL)
    assert module is not None
    found: list[list[dict[str, Any]]] = []
    for name, code in ("with", module[0]), ("without", blank_comments(module[0])):
        (tmp_path / name).mkdir()
        (tmp_path / name / "t.sv").write_text(code)
        found.append(_entries(tmp_path / name))
    assert found[0] == found[1]
    assert [e["synchronizer"]["kind"] for e in found[0]] == [kind]
    if evidence:
        assert found[0][0]["synchronizer"]["evidence"] == evidence


#: Tokens, as the comments may stand between them.
_TOKEN = re.compile(r"""\(\*|\*\)|"[^"]*"|\d*'[bdh]\w+|\w+|<=|>>|\S""")
_DESIGN = (
    "module top (input logic ca, cb, input logic [3:0] d, output logic [3:0] r);"
    ' logic [3:0] b, q; (* ASYNC_REG = "TRUE" *) logic [3:0] s;'
    " always_ff @(posedge ca) b <= d; always_ff @(posedge ca) q <= b ^ (b >> 1);"
    " always_ff @(posedge cb) begin s <= q; r <= s; end endmodule\n"
)


@pytest.mark.parametrize("comment", ["/* c */", "// q <= d;\n", '/* " */'])
def test_a_comment_between_any_two_tokens(tmp_path: Path, comment: str) -> None:
    """All at once, and in the string of the attribute none."""
    (tmp_path / "t.sv").write_text(_DESIGN)
    plain = [(e["driver_id"].split("@")[0], e["synchronizer"]) for e in _entries(tmp_path)]
    assert [s["kind"] for _driver, s in plain] == ["gray"]
    (tmp_path / "t.sv").write_text(f" {comment} ".join(_TOKEN.findall(_DESIGN)))
    assert [(e["driver_id"].split("@")[0], e["synchronizer"]) for e in _entries(tmp_path)] == plain


@pytest.mark.parametrize(
    ("text", "blank"),
    [
        ("a /* b */ c", "a         c"),
        ("a // b\nc", "a \nc"),
        ("a /* b\n c */ d", "a     \n      d"),
        ('"// no" /* " */ "/*" x', '"// no"         "/*" x'),
        (r'"\"//" // y', r'"\"//" '),
        ("\\a//b c /**/", "\\a//b c     "),
        ("always @(*/* all */) a", "always @(*         ) a"),
        ("a / b * c", "a / b * c"),
        ("a /* open", "a        "),
    ],
)
def test_blanks_for_comments(text: str, blank: str) -> None:
    """What is left keeps its line and column."""
    assert blank_comments(text) == blank


def test_the_parser_looks_for_no_comments() -> None:
    """The grammar has no node type `comment`, and the others are gone by then."""
    source = Path(systemverilog.__file__).read_text()
    assert not re.search(r"""["'](?:\w+_)?comment["']""", source)
