"""The stored ``clock_domains`` payload within budget (#207).

After #200 the no-defines clock-domains answer on a real SoC grew past
grepping the RTL. Three rules keep it small without losing a count or an
entry that needs review:

* entries are stored without their default-valued keys (absent ``scope`` /
  ``conditional`` mean ``null``, absent ``declared_safe`` / ``collapsed``
  mean ``false``, absent ``instance_count`` / ``instances`` mean ``0`` /
  ``[]``, absent ``aliases`` means ``[clock]``);
* the listed-entry cap cuts the least useful entries first: entries that
  count as unsynchronized are listed first, then synchronized ones, and
  `` `ifdef``-alternative crossings not counted (synchronized in the selected
  branch) last;
* a cut list says so (``cdc_suspects_truncated`` / ``cdc_suppressed_truncated``).
"""

from __future__ import annotations

import json
import random
import shutil
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import run_build
from hdl_kgraph.storage.query import GraphQuery

_SYNC = {"kind": "n_flop", "stages": 2, "confidence": 1.0, "evidence": "structure"}

_COUNTS = (
    "cdc_suspect_count",
    "unsynchronized_count",
    "cdc_suppressed_count",
    "cdc_site_count",
    "cdc_group_count",
    "unsynchronized_group_count",
    "conditional_excluded_count",
)


def _occurrence(name: str, **overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "signal_id": f"f.sv::signal:m.{name}",
        "signal_name": name,
        "file": "f.sv",
        "line": 3,
        "driver_id": "f.sv::process:m.always@4",
        "driver_domain": "a_clk",
        "reader_id": "f.sv::process:m.always@5",
        "reader_domain": "b_clk",
        "confidence": 1.0,
        "declared_safe": False,
        "driver_instance": None,
        "reader_instance": None,
        "synchronizer": None,
        "conditional": None,
        "site": None,
    }
    return base | overrides


def _mixed() -> list[dict[str, Any]]:
    """Two of each tier, named so that name order alone would interleave them."""
    return [
        _occurrence("a_sync", synchronizer=_SYNC),
        _occurrence("b_sync", synchronizer=_SYNC),
        # `ifdef alternatives the selected branch synchronizes: not counted.
        _occurrence("a_alt", conditional={"alternative": "n_flop"}),
        _occurrence("b_alt", conditional={"alternative": "n_flop"}),
        # Unsynchronized and counted; the second is an `ifdef alternative with
        # no synchronized branch, which still counts.
        _occurrence("y_raw"),
        _occurrence("z_raw", conditional={"alternative": None}),
    ]


def _payload(suspects: list[dict[str, Any]]) -> dict[str, Any]:
    return summary.assemble_clock_payload("complete", [], suspects, [], [])


# -- the cap cuts the least useful entries first --------------------------------


def test_listing_order_is_unsynchronized_synchronized_then_excluded() -> None:
    payload = _payload(_mixed())
    assert [s["signal_name"] for s in payload["cdc_suspects"]] == [
        "y_raw",
        "z_raw",
        "a_sync",
        "b_sync",
        "a_alt",
        "b_alt",
    ]
    assert "cdc_suspects_truncated" not in payload


def test_the_cap_never_cuts_an_unsynchronized_entry_before_the_rest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    full = _payload(_mixed())
    monkeypatch.setattr(summary, "MAX_CDC_ENTRIES", 3)
    capped = _payload(_mixed())
    # Both counted entries survive; the excluded `ifdef alternatives go first.
    assert [s["signal_name"] for s in capped["cdc_suspects"]] == ["y_raw", "z_raw", "a_sync"]
    assert capped["cdc_suspects_truncated"] is True
    # Only what is listed changes: every count is exact.
    assert {k: capped[k] for k in _COUNTS} == {k: full[k] for k in _COUNTS}
    assert capped["cdc_suspect_count"] == 6
    assert capped["unsynchronized_count"] == 2
    assert capped["cdc_group_count"] == 6
    assert capped["unsynchronized_group_count"] == 2
    assert capped["conditional_excluded_count"] == 2


def test_cutting_unsynchronized_entries_is_explicit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(summary, "MAX_CDC_ENTRIES", 1)
    payload = _payload(_mixed())
    assert [s["signal_name"] for s in payload["cdc_suspects"]] == ["y_raw"]
    assert payload["cdc_suspects_truncated"] is True
    assert payload["unsynchronized_group_count"] == 2 > len(payload["cdc_suspects"])


def test_a_cut_suppressed_list_is_marked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(summary, "MAX_CDC_ENTRIES", 1)
    payload = _payload([_occurrence(n, declared_safe=True) for n in ("p", "q")])
    assert len(payload["cdc_suppressed"]) == 1
    assert payload["cdc_suppressed_truncated"] is True
    assert payload["cdc_suppressed_count"] == 2
    assert "cdc_suspects_truncated" not in payload


def test_the_order_is_total_and_input_order_free(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(summary, "MAX_CDC_ENTRIES", 4)
    occurrences = [o | {"reader_instance": f"t{i}.u"} for o in _mixed() for i in range(3)]
    expected = _payload(occurrences)
    for seed in range(5):
        shuffled = list(occurrences)
        random.Random(seed).shuffle(shuffled)
        assert _payload(shuffled) == expected


# -- default-valued keys are left out -------------------------------------------


def test_suspect_defaults_are_left_out() -> None:
    payload = _payload(_mixed() + [_occurrence("s", declared_safe=True)])
    by_name = {s["signal_name"]: s for s in payload["cdc_suspects"]}
    for entry in payload["cdc_suspects"]:
        assert "declared_safe" not in entry  # absent means false
        assert "scope" not in entry  # absent means null: an unscoped crossing
    assert "conditional" not in by_name["y_raw"]  # absent means null
    # A non-null mark is kept, including one with no synchronized branch.
    assert by_name["z_raw"]["conditional"] == {"alternative": None}
    assert by_name["a_alt"]["conditional"] == {"alternative": "n_flop"}
    # Keys that carry meaning when null stay: `synchronizer: null` is the verdict.
    assert by_name["y_raw"]["synchronizer"] is None
    (suppressed,) = payload["cdc_suppressed"]
    assert suppressed["declared_safe"] is True


def test_domain_defaults_are_left_out() -> None:
    base = {
        "clock": "clk",
        "qualified_name": "m.clk",
        "file": "f.sv",
        "line": 1,
        "process_count": 1,
        "signal_count": 1,
        "min_confidence": 1.0,
    }
    plain = summary.compact_domain(
        base | {"aliases": ["clk"], "collapsed": False, "instance_count": 0, "instances": []}
    )
    assert plain == base
    rich = base | {
        "aliases": ["clk", "clk_i"],
        "collapsed": True,
        "instance_count": 2,
        "instances": ["a.u", "b.u"],
    }
    assert summary.compact_domain(rich) == rich
    # A domain with no net name keeps its (empty) alias list: it is not `[clock]`.
    unnamed = base | {"clock": "f.sv::port:m.clk", "aliases": []}
    assert summary.compact_domain(unnamed)["aliases"] == []


# -- readers see the same report from either shape ------------------------------


def _expand(payload: dict[str, Any]) -> dict[str, Any]:
    """The payload as stored before #207, every default spelled out."""
    out = dict(payload)
    out["domains"] = [
        {"aliases": [d["clock"]], **summary.DOMAIN_DEFAULTS, **d} for d in payload["domains"]
    ]
    for key in ("cdc_suspects", "cdc_suppressed"):
        out[key] = [{**summary.CDC_DEFAULTS, **s} for s in payload[key]]
    return out


@pytest.fixture
def cdc_project(tmp_path: Path, fixtures_dir: Path) -> Path:
    for name in ("cdc_branch_sync.sv", "cdc_multi_top.sv", "multi_instance_clock.sv"):
        shutil.copy(fixtures_dir / name, tmp_path / name)
    run_build(tmp_path)
    return tmp_path


def test_cli_reports_are_unchanged_by_the_omission(
    cdc_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = ["--db", str(cdc_project / ".hdl-kgraph" / "graph.db")]
    compact = GraphQuery(cdc_project / ".hdl-kgraph" / "graph.db").clock_domains()
    # The fixtures exercise every omitted key both ways.
    assert any("aliases" in d for d in compact["domains"])
    assert any("aliases" not in d for d in compact["domains"])
    assert any("instances" in d for d in compact["domains"])
    assert any("scope" in s for s in compact["cdc_suspects"])
    assert any("scope" not in s for s in compact["cdc_suspects"])
    assert any("conditional" in s for s in compact["cdc_suspects"])

    def run(args: list[str]) -> str:
        result = CliRunner().invoke(main, ["query", *args, *db])
        assert result.exit_code == 0, result.output
        return result.output

    reports = {args: run(list(args)) for args in (("cdc",), ("clock-domains",))}
    expanded = _expand(compact)
    monkeypatch.setattr(GraphQuery, "clock_domains", lambda self: json.loads(json.dumps(expanded)))
    for args, text in reports.items():
        assert run(list(args)) == text


def test_review_digest_counts_are_unchanged_by_the_omission(cdc_project: Path) -> None:
    from hdl_kgraph.review import _clock_counts

    compact = GraphQuery(cdc_project / ".hdl-kgraph" / "graph.db").clock_domains()
    assert _clock_counts(compact) == _clock_counts(_expand(compact))


def test_mental_model_section_is_unchanged_by_the_omission(cdc_project: Path) -> None:
    from hdl_kgraph.storage.mental_model import _clock_section

    compact = GraphQuery(cdc_project / ".hdl-kgraph" / "graph.db").clock_domains()
    assert _clock_section(compact, 50) == _clock_section(_expand(compact), 50)
