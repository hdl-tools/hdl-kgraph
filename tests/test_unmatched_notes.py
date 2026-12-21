"""#330: ``query cdc`` / ``query rdc`` note lines, and the docs' source order.

An ``sdc_guard`` or ``sdc_generated_clock`` entry of ``unmatched_names``
was printed under the generic ``note: matches no net, so it ties or merges
nothing`` line, which says nothing true of either: a guard object that does
not exist (or, negated, exists) turns the commands under it off, and a
generated clock whose master is not known is not added by
``-include_generated_clocks``. Each now has a note line of its own, with
the build warning's reason. Separately, the docs called several sources
"last in the source order" although only ``UNMATCHED_SOURCES[-1]`` is.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.graph.clocks import UNMATCHED_SOURCES
from hdl_kgraph.pipeline import default_db_path
from hdl_kgraph.storage.sqlite_store import SqliteStore

_DIR = "unmatched_notes"

_STATIC = "note: matches no net, so it ties or merges nothing: scan_mod ([cdc] static)."
_GUARD = (
    "note: SDC guard object does not exist, so the commands under it are not read: "
    "nope (get_ports, c.sdc:5)."
)
_PRESENT = (
    "note: SDC guard object exists, so the commands that need it absent are not read: "
    "clk_c (get_ports, c.sdc:6)."
)
_GENERATED = (
    "note: generated clock's master is not known, so -include_generated_clocks does not "
    "add it: cdiv (c.sdc:3; its -source objects carry no clock)."
)


def _build(tmp_path: Path, fixtures_dir: Path, *, sdc: bool = True, static: bool = True) -> str:
    root = tmp_path / "r"
    root.mkdir()
    (root / "top.sv").write_text((fixtures_dir / _DIR / "top.sv").read_text())
    if sdc:
        (root / "c.sdc").write_text((fixtures_dir / _DIR / "c.sdc").read_text())
    if static:
        (root / "hdl-kgraph.toml").write_text('[cdc]\nstatic = ["scan_mod"]\n')
    result = CliRunner().invoke(main, ["build", str(root)])
    assert result.exit_code == 0, result.output
    return str(default_db_path(root))


def _notes(db: str, command: str) -> list[str]:
    result = CliRunner().invoke(main, ["query", command, "--db", db])
    assert result.exit_code == 0, result.output
    return [line for line in result.output.splitlines() if line.startswith("note:")]


@pytest.mark.parametrize("command", ["cdc", "rdc"])
def test_guard_and_generated_clock_have_their_own_notes(
    tmp_path: Path, fixtures_dir: Path, command: str
) -> None:
    db = _build(tmp_path, fixtures_dir)
    assert _notes(db, command) == [_STATIC, _GUARD, _PRESENT, _GENERATED]


@pytest.mark.parametrize("command", ["cdc", "rdc"])
def test_without_a_generic_row_the_own_notes_still_show(
    tmp_path: Path, fixtures_dir: Path, command: str
) -> None:
    db = _build(tmp_path, fixtures_dir, static=False)
    assert _notes(db, command) == [_GUARD, _PRESENT, _GENERATED]


@pytest.mark.parametrize("command", ["cdc", "rdc"])
def test_a_static_miss_keeps_the_generic_note(
    tmp_path: Path, fixtures_dir: Path, command: str
) -> None:
    """The boundary: a ``[cdc] static`` miss alone is unchanged."""
    db = _build(tmp_path, fixtures_dir, sdc=False)
    assert _notes(db, command) == [_STATIC]


def test_the_payload_is_unchanged(tmp_path: Path, fixtures_dir: Path) -> None:
    """Only the CLI text changes: the entries and their order are as before."""
    db = _build(tmp_path, fixtures_dir)
    payload = json.loads(SqliteStore(Path(db)).load_summary("clock_domains") or "{}")
    assert [(u["source"], u["name"]) for u in payload["unmatched_names"]] == [
        ("static", "scan_mod"),
        ("sdc_guard", "clk_c"),
        ("sdc_guard", "nope"),
        ("sdc_generated_clock", "cdiv"),
    ]


# -- the docs -------------------------------------------------------------------

_DOCS = Path(__file__).resolve().parent.parent / "docs" / "usage"
_SOURCE = re.compile(r"`(" + "|".join(map(re.escape, UNMATCHED_SOURCES)) + r")`")


def test_only_the_last_source_is_called_last_in_the_source_order() -> None:
    """Each "last in the source order" is said of ``UNMATCHED_SOURCES[-1]``:
    the nearest source named before it, in the same paragraph, is the last."""
    seen = 0
    for path in sorted(_DOCS.glob("*.md")):
        for paragraph in re.split(r"\n\s*\n", path.read_text()):
            text = " ".join(paragraph.split())
            for hit in re.finditer(r"last in the source order", text):
                named = _SOURCE.findall(text[: hit.start()])
                assert named, f"{path.name}: no source before {text[: hit.end()][-120:]!r}"
                assert named[-1] == UNMATCHED_SOURCES[-1], (
                    f"{path.name}: {named[-1]} is called last in the source order"
                )
                seen += 1
    assert seen, "the docs no longer say which source is last"
