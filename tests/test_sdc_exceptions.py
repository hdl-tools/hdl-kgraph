"""#262: SDC exceptions and clocks reach only the instances their object names.

Pass 2 resolves ``get_pins u0/src_q`` to the module-level net ``xsub.src_q``.
Where ``xsub`` is expanded per instance path (#180), that net stands for one
copy per instance; a ``set_false_path`` endpoint, or a clock defined on a pin,
must reach only the copies the SDC path names (``clocks.SdcObjects``).
"""

from __future__ import annotations

import json
from pathlib import Path

from hdl_kgraph.graph import clocks
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore

_DIR = "sdc_exceptions"
_SV = "sdc_exc.sv"


def _build(tmp_path: Path, fixtures_dir: Path, sdc: str | None, text: str | None = None) -> Path:
    (tmp_path / _SV).write_text((fixtures_dir / _DIR / _SV).read_text())
    if sdc is not None:
        (tmp_path / "c.sdc").write_text((fixtures_dir / _DIR / sdc).read_text())
    if text is not None:
        (tmp_path / "c.sdc").write_text(text)
    run_build(tmp_path)
    return default_db_path(tmp_path)


def _verdicts(db: Path) -> dict[tuple[str, str | None], bool]:
    """``(signal, reader instance) -> covered by an SDC declaration`` of every
    NetworkX suspect (``declared_safe``, or ``declared_async``: a domain-level
    declaration over an unsynchronized crossing, #276), after checking the
    SQL clock summary lists the same split."""
    g, _f, _m = SqliteStore(db).load()
    suspects = clocks.cdc_suspects(g)
    out = {
        (s.signal_name, s.reader_instance): s.declared_safe or s.declared_async for s in suspects
    }
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    listed = {e["signal_name"] for e in payload.get("cdc_suspects", [])}
    assert listed == {s.signal_name for s in suspects if not s.declared_safe}
    flagged = {e["signal_name"] for e in payload.get("cdc_suspects", []) if e.get("declared_async")}
    assert flagged == {s.signal_name for s in suspects if s.declared_async}
    return out


_CLOCKS = (
    "create_clock -name a -period 10 [get_ports ca]\n"
    "create_clock -name b -period 10 [get_ports cb]\n"
    "create_clock -name c -period 10 [get_ports cc]\n"
)

_NONE = {
    ("src_q", "xtop.u0"): False,
    ("src_q", "xtop.u1"): False,
    ("once_q", None): False,
    ("top_q", None): False,
    ("same_q", None): False,
}


def test_without_exceptions_every_crossing_is_listed(tmp_path: Path, fixtures_dir: Path) -> None:
    assert _verdicts(_build(tmp_path, fixtures_dir, None, _CLOCKS)) == _NONE


def test_an_endpoint_in_one_instance_suppresses_only_that_instance(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """The issue's repro: ``u0/src_q`` hides u0's crossing, not u1's (ca -> cc).
    An endpoint in a module instantiated once, or at the top level, keeps its
    verdict; one in a module that would be analysed once for two instances
    (``u3`` of ``xsame``, next to ``u4``) expands it per instance path (#279)
    and suppresses u3's crossing only."""
    assert _verdicts(_build(tmp_path, fixtures_dir, "sdc_exc.sdc")) == {
        ("src_q", "xtop.u0"): True,
        ("src_q", "xtop.u1"): False,
        ("once_q", None): True,
        ("top_q", None): True,
        ("same_q", "xtop.u3"): True,
        ("same_q", "xtop.u4"): False,
    }


def test_a_glob_path_names_every_instance_it_matches(tmp_path: Path, fixtures_dir: Path) -> None:
    text = _CLOCKS + "set_false_path -from [get_pins u*/src_q]\n"
    verdicts = _verdicts(_build(tmp_path, fixtures_dir, None, text))
    assert verdicts[("src_q", "xtop.u0")] and verdicts[("src_q", "xtop.u1")]


def test_an_object_that_names_no_single_copy_suppresses_nothing(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """A bare net name (no instance path) on a net with two copies in one
    elaboration, and a path naming no instance: the error is on the safe
    side, reporting the crossing."""
    for obj in ("[get_nets src_q]", "[get_pins u9/src_q]", "[get_pins u1/u0/src_q]"):
        text = _CLOCKS + f"set_false_path -from {obj}\n"
        db = _build(tmp_path, fixtures_dir, None, text)
        assert _verdicts(db) == _NONE, obj


def test_a_parent_path_is_checked_above_the_instance(tmp_path: Path, fixtures_dir: Path) -> None:
    """``xtop/u0/src_q`` would only match if some instance named ``xtop``
    instantiated the unit holding ``u0``; none does (``xtop`` is the top)."""
    text = _CLOCKS + "set_false_path -from [get_pins xtop/u0/src_q]\n"
    assert _verdicts(_build(tmp_path, fixtures_dir, None, text)) == _NONE


def test_a_clock_on_one_instance_pin_is_only_that_instance_clock(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """``create_clock [get_pins u0/clk_b]`` names u0's capture clock (cb), not
    u1's (cc): a clock group a / b suppresses the cb crossings only."""
    assert _verdicts(_build(tmp_path, fixtures_dir, "sdc_exc_clocks.sdc")) == {
        ("src_q", "xtop.u0"): True,
        ("src_q", "xtop.u1"): False,
        ("once_q", None): False,
        ("top_q", None): True,
        ("same_q", None): True,
    }


def test_a_clock_false_path_between_instance_pin_clocks(tmp_path: Path, fixtures_dir: Path) -> None:
    assert _verdicts(_build(tmp_path, fixtures_dir, "sdc_exc_clock_fp.sdc")) == {
        ("src_q", "xtop.u0"): True,
        ("src_q", "xtop.u1"): False,
        ("once_q", None): False,
        ("top_q", None): True,
        ("same_q", None): True,
    }
