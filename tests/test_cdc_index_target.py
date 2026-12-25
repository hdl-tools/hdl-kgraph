"""The register behind a run-time index of an assigned net crosses (#623).

`assign w[i] = e;` did not read `i`, nor did anything with a member behind the
index (`sa[i].a`). The reference is `w[i] = e;` in an `always_comb`.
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

_LINE = "assign w[i] = e;"
_BEFORE, _CHAIN = "logic_before_sync", "logic_in_chain"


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
    text = (fixtures_dir / "cdc_index_target" / "top.sv").read_text()
    assert text.count(f"  {_LINE}\n") == 1
    (root / "top.sv").write_text(text.replace(f"  {_LINE}\n", f"  {body}\n"))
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
    ("body", "net"),
    [
        (_LINE, "w"),
        ("assign w[i+:1] = e;", "w"),
        ("assign w[1-:i] = e; assign w[i-:1] = e;", "w"),
        ("assign {w[i], n} = {e, e};", "w"),
        ("assign w[iv[0]] = e;", "w"),
        ("assign w[(i)] = e;", "w"),
        ("assign w[~i] = e;", "w"),
        ("assign w[i & d] = e;", "w"),
        ("assign w[i ? K : G] = e;", "w"),
        ("and g (w[i], e, d);", "w"),
        ("assign sa[i].a = e;", "sa"),
        ("always_comb sa[i].a = e;", "sa"),
        ("sync v (.cb(ca), .d(e), .q(sa[i].a));", "sa"),
        ("assign n = sa[i].a;", "d"),
        ("assign n = ~sa[i].a;", "d"),
        ("wire t = sa[i].a; assign n = t;", "d"),
        ("sync v (.cb(cb), .d(sa[i].a), .q());", "d"),
    ],
)
def test_a_run_time_index_is_read(tmp_path: Path, fixtures_dir: Path, body: str, net: str) -> None:
    found = _crossings(tmp_path, fixtures_dir, body)
    assert (net, "ca", "cb", _BEFORE) in found
    assert {row[3] for row in found} == {_BEFORE}


@pytest.mark.parametrize(
    "body",
    [
        "always_ff @(posedge cb) if (sa[i].a) p <= e;",
        "always_ff @(posedge cb) sa[i].b <= e;",
        "always_ff @(posedge cb) p <= sa[i].b;",
    ],
)
def test_an_index_before_a_member_in_a_register(
    tmp_path: Path, fixtures_dir: Path, body: str
) -> None:
    assert _crossings(tmp_path, fixtures_dir, body) == [("i", "ca", "cb", _CHAIN)]


@pytest.mark.parametrize("target", ["w[i]", "w[i+:1]", "w[iv[1]]"])
def test_an_assign_is_judged_like_always_comb(
    tmp_path: Path, fixtures_dir: Path, target: str
) -> None:
    found = _crossings(tmp_path / "a", fixtures_dir, f"assign {target} = a_q;")
    assert found == _crossings(tmp_path / "b", fixtures_dir, f"always_comb {target} = a_q;")
    assert found == [("w", "ca", "cb", _BEFORE)]


@pytest.mark.parametrize(
    "index", ["0", "K", "G", "PK", "E0", "index_pkg::PK", "K+:1", "1:K", "PK+:1", "K + PK"]
)
def test_a_constant_index_is_no_read(tmp_path: Path, fixtures_dir: Path, index: str) -> None:
    """Nothing but the data crosses, and the target is a plain copy of it."""
    body = f"assign w[{index}] = a_q; assign n = w[0];"
    found = _crossings(tmp_path, fixtures_dir, body)
    assert ("d", "ca", "cb", "n_flop") in found
    assert {row[3] for row in found} == {"n_flop", "no_synchronizer"}
    assert _crossings(tmp_path / "none", fixtures_dir, f"assign w[{index}] = e;") == []


@pytest.mark.parametrize("target", ["w[g]", "w[g+:1]", "sa[g].a", "w[g ^ K]"])
def test_a_generate_index_is_no_read(tmp_path: Path, fixtures_dir: Path, target: str) -> None:
    body = f"for (genvar g = 0; g < 2; g++) begin : gen\n    assign {target} = e;\n  end"
    assert _crossings(tmp_path, fixtures_dir, body) == []


def test_vhdl_reads_the_index_of_a_target(tmp_path: Path) -> None:
    (tmp_path / "top.vhd").write_text(
        "library ieee; use ieee.std_logic_1164.all; use ieee.numeric_std.all;\n"
        "entity top is port (ca, cb, d, e : in std_logic;\n"
        "  q : out std_logic_vector(1 downto 0)); end;\n"
        "architecture a of top is\n"
        "  signal i : unsigned(0 downto 0);\n"
        "  signal w : std_logic_vector(1 downto 0);\nbegin\n"
        "  process (ca) begin if rising_edge(ca) then i(0) <= d; end if; end process;\n"
        "  w(to_integer(i)) <= e;\n"
        "  process (cb) begin if rising_edge(cb) then q <= w; end if; end process;\nend;\n"
    )
    found = [(e["signal_name"], e["driver_domain"]) for e in _payload(tmp_path)["cdc_suspects"]]
    assert found == [("w", "ca")]


def _reads(body: str, imports: str = "") -> set[str]:
    text = (
        f"module m({imports}input logic x, i, j, output logic [3:0] w);\n  logic [3:0] v;\n"
        f"  localparam K = 1;\n  st s [4];\n  {body}\nendmodule\n"
    )
    if imports:
        text = text.replace(f"({imports}", f" {imports} (")
    ir = SystemVerilogParser().parse(Path("m.sv"), text)
    return {r.target_name for r in ir.unresolved_refs if r.edge_kind is EdgeKind.READS}


@pytest.mark.parametrize(
    ("body", "reads"),
    [
        ("assign w[i] = x;", {"i", "x"}),
        ("assign w[i][j] = x;", {"i", "j", "x"}),
        ("assign w[v[i]] = x;", {"v", "i", "x"}),
        ("assign s[i].a[j] = x;", {"i", "j", "x"}),
        ("assign w[s[i].a] = x;", {"s", "i", "x"}),
        ("assign w[f(i)] = x;", {"i", "x"}),
        # A net or a constant of the package: the link knows which (#573).
        ("assign w[p::K] = x;", {"p::K", "x"}),
        ("assign w[i+:K] = x;", {"i", "x"}),
        ("assign w[i:j] = x;", {"x"}),
        ("assign x = s[i].a;", {"s", "i"}),
        ("assign x = (s[i].a);", {"s", "i"}),
        # Nobody declares it: it may be a signal.
        ("assign w[u] = x;", {"u", "x"}),
    ],
)
def test_the_reads_of_an_assign(body: str, reads: set[str]) -> None:
    assert _reads(body) == reads


@pytest.mark.parametrize(
    ("imports", "body", "reads"),
    [
        ("import p::*;", "assign w[PK] = x;", {"x"}),
        ("import p::PK;", "assign w[PK] = x;", {"x"}),
        ("import p::OTHER;", "assign w[PK] = x;", {"PK", "x"}),
        ("import p::*;", "assign w[i] = x;", {"i", "x"}),
        # A declaration may be lost with the text that does not parse.
        ("import p::*;", "logic = ; assign w[PK] = x;", {"PK", "x"}),
    ],
)
def test_a_name_from_a_package_is_a_constant(imports: str, body: str, reads: set[str]) -> None:
    assert _reads(body, imports) == reads
