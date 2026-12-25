"""The note of ``query cdc`` / ``query rdc`` on a register's cell or on a pin that is
not read says what to write, as the build warning does (#414)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.pipeline import default_db_path, run_build

_CLOCKS = "".join(
    f"create_clock -name {name} -period {period} [get_ports {port}]\n"
    for name, period, port in (("a", 5, "ca"), ("b", 7, "cb"), ("c", 11, "cc"), ("e", 13, "cd"))
)


def _outputs(root: Path, fixtures_dir: Path, design: str, line: str) -> tuple[str, list[str]]:
    """The build warning on *line* and what the two queries print."""
    shutil.copy(fixtures_dir / "sdc_register_output_pins" / design, root / design)
    (root / "c.sdc").write_text(f"{_CLOCKS}{line}\n")
    said = [w for w in run_build(root, options=BuildOptions()).warnings if "c.sdc" in w]
    assert len(said) == 1
    out = []
    for query in ("cdc", "rdc"):
        args = ["query", query, "--db", str(default_db_path(root))]
        result = CliRunner().invoke(main, args)
        assert result.exit_code == 0, result.output
        out.append(result.output)
    return said[0], out


@pytest.mark.parametrize(
    ("design", "line", "head", "hint"),
    [
        (
            "case.sv",
            "set_case_analysis 0 [get_cells p1/sel_reg]",
            "p1/sel_reg (set_case_analysis, c.sdc:5",
            "set_case_analysis takes pins and ports, not a cell: name the register's output pin "
            "'p1/sel_reg/Q'",
        ),
        (
            "case.sv",
            "set_case_analysis 0 [get_pins p1/sel_reg/D]",
            "p1/sel_reg/D (set_case_analysis, c.sdc:5",
            "'D' is an input pin of the register, and a constant there is not carried through "
            "the flop: name its output pin 'p1/sel_reg/Q' to tie the net it drives",
        ),
        (
            "case.sv",
            "set_case_analysis 0 [get_pins p1/sel_reg/QN]",
            "p1/sel_reg/QN (set_case_analysis, c.sdc:5",
            "'QN' is the register's inverted output, whose constant is not carried back to 'Q': "
            "name 'p1/sel_reg/Q' with the opposite value",
        ),
        (
            "clock.sv",
            "create_clock -name z -period 3 [get_pins p1/div_reg/CK]",
            "p1/div_reg/CK (SDC clock z, c.sdc:5",
            "'CK' is an input pin of the register, and a clock defined there reaches that flop "
            "alone, which the graph does not hold: name the register's output pin 'p1/div_reg/Q' "
            "for a clock the flop drives, or the net feeding 'CK'",
        ),
        (
            "clock.sv",
            "create_clock -name z -period 3 [get_cells p1/div_reg]",
            "p1/div_reg (SDC clock z, c.sdc:5",
            "a clock is defined on pins and ports, not a cell: name the register's output pin "
            "'p1/div_reg/Q'",
        ),
    ],
)
def test_the_note_has_the_hint_of_the_warning(
    tmp_path: Path, fixtures_dir: Path, design: str, line: str, head: str, hint: str
) -> None:
    warning, outputs = _outputs(tmp_path, fixtures_dir, design, line)
    assert warning.endswith(f"; {hint}")
    note = f"note: matches no net, so it ties or merges nothing: {head}; {hint})."
    for output in outputs:
        assert note in output.splitlines()


def test_an_unknown_name_has_no_hint(tmp_path: Path, fixtures_dir: Path) -> None:
    line = "set_case_analysis 0 [get_nets p1/nosuch]"
    _warning, outputs = _outputs(tmp_path, fixtures_dir, "case.sv", line)
    note = (
        "note: matches no net, so it ties or merges nothing: "
        "p1/nosuch (set_case_analysis, c.sdc:5)."
    )
    for output in outputs:
        assert note in output.splitlines()
