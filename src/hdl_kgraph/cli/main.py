"""hdl-kgraph CLI entry point.

The command implementations live in focused submodules (``build``, ``query``,
``analyze``, ``serve``); this module assembles them into the ``main`` group and
is the console-script / ``python -m hdl_kgraph`` entry point.

Subcommands are registered *lazily*: the group knows each command's module and
attribute, and imports a submodule only when that command is invoked (or when
``--help`` lists them all). Most submodules pull in networkx and the whole
build pipeline; ``serve --mcp`` needs neither before it answers the MCP
handshake, and an assistant spawning the server pays the import cost on every
session start (#181).
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

import click

from hdl_kgraph import __version__

if TYPE_CHECKING:  # pragma: no cover - typing only; resolved lazily below
    from hdl_kgraph.cli._common import _ProgressRenderer

__all__ = ["main", "_ProgressRenderer"]

#: command name -> (module, attribute), in the order ``--help`` lists them.
_COMMANDS: dict[str, tuple[str, str]] = {
    "build": ("hdl_kgraph.cli.build", "build"),
    "update": ("hdl_kgraph.cli.build", "update"),
    "merge": ("hdl_kgraph.cli.merge", "merge"),
    "watch": ("hdl_kgraph.cli.build", "watch"),
    "detect-changes": ("hdl_kgraph.cli.analyze", "detect_changes"),
    "impact": ("hdl_kgraph.cli.analyze", "impact"),
    "status": ("hdl_kgraph.cli.analyze", "status"),
    "review": ("hdl_kgraph.cli.analyze", "review"),
    "bench-link": ("hdl_kgraph.cli.bench", "bench_link"),
    "bench": ("hdl_kgraph.cli.bench", "bench"),
    "discrepancies": ("hdl_kgraph.cli.analyze", "discrepancies"),
    "enriched": ("hdl_kgraph.cli.analyze", "enriched"),
    "lint": ("hdl_kgraph.cli.analyze", "lint_cmd"),
    "metrics": ("hdl_kgraph.cli.analyze", "metrics_cmd"),
    "mental-model": ("hdl_kgraph.cli.analyze", "mental_model_cmd"),
    "visualize": ("hdl_kgraph.cli.analyze", "visualize"),
    "export": ("hdl_kgraph.cli.analyze", "export_cmd"),
    "tree": ("hdl_kgraph.cli.analyze", "tree"),
    "serve": ("hdl_kgraph.cli.serve", "serve"),
    "setup": ("hdl_kgraph.cli.serve", "setup"),
    "query": ("hdl_kgraph.cli.query", "query"),
    "tools": ("hdl_kgraph.cli.tools", "tools"),
}


class _LazyGroup(click.Group):
    """A group that imports a subcommand's module only when it is needed."""

    def list_commands(self, ctx: click.Context) -> list[str]:
        return [*_COMMANDS, *(name for name in super().list_commands(ctx) if name not in _COMMANDS)]

    def get_command(self, ctx: click.Context, cmd_name: str) -> click.Command | None:
        if cmd_name in self.commands or cmd_name not in _COMMANDS:
            return super().get_command(ctx, cmd_name)
        module, attribute = _COMMANDS[cmd_name]
        command = getattr(importlib.import_module(module), attribute)
        assert isinstance(command, click.Command), (module, attribute)
        self.add_command(command, cmd_name)
        return command


@click.group(cls=_LazyGroup)
@click.version_option(version=__version__, prog_name="hdl-kgraph")
def main() -> None:
    """Build and query a knowledge graph of your HDL design.

    \b
    Exit codes (uniform across commands; text and --json agree):
      0  success — including an empty report (e.g. no CDC suspects is good news)
      1  a documented negative result: `detect-changes` found changes, or a
         name lookup (`query instances-of`, `query drivers`) matched nothing
      2  an error: bad usage, missing/foreign database, config/VCS failure, or
         an unexpected build/update failure
    """


def __getattr__(name: str) -> Any:
    # Kept importable from here for compatibility without importing the heavy
    # ``_common`` (networkx, the pipeline) on every CLI start.
    if name == "_ProgressRenderer":
        from hdl_kgraph.cli._common import _ProgressRenderer

        return _ProgressRenderer
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
