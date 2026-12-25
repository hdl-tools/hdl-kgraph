"""A struct member the grammar takes for a method call is read (#620).

At the start of parentheses, of an index or of an assignment pattern ``s.a``
parses as the call of a method ``a``, and so does any member with the name of a
built-in method. The reference for ``(s.a)`` is ``s.a`` where it parses as a name.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_SV = "always_ff @(posedge cb) q <= (s.a);"
_FF = "always_ff @(posedge cb)"
_NONE, _CHAIN, _BEFORE = "no_synchronizer", "logic_in_chain", "logic_before_sync"
_MANY = "multi_bit_n_flop"


def _payload(root: Path) -> dict[str, Any]:
    """The clock summary, on which both builders and the database agree."""
    run_build(root)
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return payload


def _crossings(root: Path, fixtures_dir: Path, body: str) -> list[tuple[str, str, str, str]]:
    """``(net, launch domain, capture domain, verdict)`` per crossing."""
    root.mkdir(exist_ok=True)
    text = (fixtures_dir / "cdc_member" / "top.sv").read_text()
    assert text.count(_SV) == 1
    (root / "top.sv").write_text(text.replace(_SV, body))
    return sorted(
        (
            e["signal_name"],
            e["driver_domain"],
            e["reader_domain"],
            e["synchronizer"]["kind"] if e["synchronizer"] else e["why"],
        )
        for e in _payload(root)["cdc_suspects"]
    )


@pytest.mark.parametrize(
    ("body", "net", "verdict"),
    [
        (_FF + " q <= (s.a);", "s", _NONE),
        (_FF + " q <= ((s.a));", "s", _NONE),
        (_FF + " q <= ~(s.a);", "s", _NONE),
        (_FF + " q <= (~s.a);", "s", _NONE),
        (_FF + " q <= {(s.a)};", "s", _NONE),
        (_FF + " q <= (s.a & d);", "s", _CHAIN),
        (_FF + " q <= (s.a) & d;", "s", _CHAIN),
        (_FF + " q <= (s.a) ? d : e;", "s", _CHAIN),
        (_FF + " if ((s.a)) q <= d;", "s", _CHAIN),
        (_FF + " case ((s.a)) 1: q <= d; default: q <= e; endcase", "s", _CHAIN),
        (_FF + " q <= dv[(s.a)];", "s", _CHAIN),
        (_FF + " qv[(s.a)] <= d;", "s", _CHAIN),
        (_FF + " begin m <= (s.a); q <= m; end", "s", _MANY),
        (_FF + " begin m = (s.a); q <= m; end", "s", _NONE),
        ("assign n = (s.a); " + _FF + " q <= n;", "n", _NONE),
        ("wire w = (s.a); " + _FF + " q <= w;", "w", _NONE),
        ("assign n = (s.a) & d; " + _FF + " q <= n;", "n", _BEFORE),
        ("always_comb n = (s.a); " + _FF + " q <= n;", "n", _NONE),
        ("and g (n, (s.a), d); " + _FF + " q <= n;", "n", _BEFORE),
        ("cap u (.cb(cb), .d((s.a)), .q(q));", "d", _NONE),
        ("cap u (cb, (s.a), q);", "d", _NONE),
        ("sync u (.cb(cb), .d((s.a)), .q(q));", "d", _MANY),
        ("function automatic logic f(); return (s.a); endfunction " + _FF + " q <= f();",
         "s", _CHAIN),
        ("function automatic logic f(input logic x); return x; endfunction "
         + _FF + " q <= f((s.a));", "s", _CHAIN),
        # A task with it is still followed as if written in place (#272).
        ("task automatic k(output logic o); o = (s.a); endtask "
         + _FF + " begin k(m); q <= m; end", "s", _NONE),
        # Members of members, of an element, and with a select.
        (_FF + " q <= (t.x.a);", "t", _NONE),
        (_FF + " q <= (sa[1].a);", "sa", _NONE),
        ("`define P(x) (x)\n" + _FF + " q <= `P(s.a);", "s", _NONE),
    ],
)  # fmt: skip
def test_a_member_in_parentheses_reads_as_the_member(
    tmp_path: Path, fixtures_dir: Path, body: str, net: str, verdict: str
) -> None:
    expected = [(net, "ca", "cb", verdict)]
    assert _crossings(tmp_path / "a", fixtures_dir, body) == expected
    plain = body
    for member in ("s.a", "t.x.a", "sa[1].a"):
        plain = plain.replace(f"({member})", f"{{{member}}}")
    if plain != body:  # the same member where it parses as a name
        assert _crossings(tmp_path / "b", fixtures_dir, plain) == expected


@pytest.mark.parametrize(
    ("body", "net"),
    [
        # Without parentheses of its own, but still taken for a method.
        (_FF + " qv <= '{s.a, d};", "s"),
        (_FF + " q <= dv[s.a];", "s"),
        # The name of a built-in method: a member, or a method without its `()`.
        (_FF + " q <= t.last;", "t"),
        (_FF + " q <= (t.last);", "t"),
        # Method calls read their object, and what they compute is logic.
        (_FF + " q <= v.or();", "v"),
        (_FF + " q <= v.or;", "v"),
        (_FF + " q <= es.next();", "es"),
        (_FF + " q <= es.next;", "es"),
        (_FF + " begin m <= v.or(); q <= m; end", "v"),
        (_FF + " begin m <= es.next; q <= m; end", "es"),
        (_FF + " q <= sa[1].get();", "sa"),
        (_FF + " q <= member_pkg::f((s.a));", "s"),
    ],
)
def test_a_method_reads_its_object(tmp_path: Path, fixtures_dir: Path, body: str, net: str) -> None:
    assert _crossings(tmp_path, fixtures_dir, body) == [(net, "ca", "cb", _CHAIN)]


def test_a_clock_in_parentheses(tmp_path: Path, fixtures_dir: Path) -> None:
    """The process had no clock at all, so nothing it captures was listed."""
    body = "assign s2.a = cb; always_ff @(posedge (s2.a)) q <= v[0];"
    body = "typedef struct packed {logic a;} one_t; one_t s2; " + body
    found = _crossings(tmp_path / "a", fixtures_dir, body)
    assert [row[0] for row in found] == ["v"]
    assert found == _crossings(
        tmp_path / "b", fixtures_dir, body.replace("(posedge (s2.a))", "(posedge s2.a)")
    )


@pytest.mark.parametrize(
    ("statement", "reads"),
    [
        ("n = (s.a);", {"s"}),
        ("n = s.a & (sa[i].b);", {"s", "sa", "i"}),
        ("n = h.get(x);", {"h", "x"}),
        ("n = h.get().a;", {"h"}),
        ("n = h.sub.get(x);", {"h", "x"}),
        ("n = qu.pop_front();", {"qu"}),
        ("n = f(x).a;", {"x"}),
        # A net or a constant of the package: the link knows which (#573).
        ("n = (pk::K);", {"pk::K"}),
        ("n = (pk::KP.a);", {"pk::KP"}),
        # A package, a class or an instance is no net.
        ("n = pk::f(x);", {"x"}),
        ("n = u.get(x);", {"x"}),
        ("n = top.u.get(x);", {"x"}),
    ],
)
def test_the_reads_of_a_process(statement: str, reads: set[str]) -> None:
    text = (
        "module m(input logic x, i);\n  logic n; st s; st sa[2]; cls h; logic qu[$];\n"
        f"  sub u ();\n  always_comb {statement}\nendmodule\n"
    )
    ir = SystemVerilogParser().parse(Path("m.sv"), text)
    assert ir.parse_error_count == 0
    found = {r.target_name for r in ir.unresolved_refs if r.edge_kind is EdgeKind.READS}
    assert found == reads


def test_an_assertion_reads_a_member_in_parentheses() -> None:
    text = "module m(input logic c); st s, t;\n  assert property (@(posedge c) (s.a) |-> t.a);\n"
    ir = SystemVerilogParser().parse(Path("m.sv"), text + "endmodule\n")
    found = {r.target_name for r in ir.unresolved_refs if r.edge_kind is EdgeKind.ASSERTS_ON}
    assert found == {"s", "t"}
