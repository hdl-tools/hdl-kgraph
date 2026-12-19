"""CLI plumbing light enough for the ``serve`` fast path.

:class:`CliError` (re-exported by ``_common``) and the ``--db`` option (re-exported
by ``_options``) live here so a command that must start quickly — ``serve
--mcp``, spawned by an assistant at every session start — can use them without
importing networkx, the parsers and the build pipeline (#181). Keep this module
free of heavy imports.
"""

from __future__ import annotations

from pathlib import Path

import click

__all__ = ["CliError", "_db_option"]


class CliError(click.ClickException):
    """An application/usage error.

    Exits ``2`` — distinct from a documented *negative result* (exit ``1``,
    e.g. ``detect-changes`` finding changes, or a name lookup matching nothing)
    and from success (``0``). This mirrors the ``git diff --exit-code``
    convention so scripts can tell "broken" from "found nothing". See the
    exit-code policy in :func:`main`'s help.
    """

    exit_code = 2


_db_option = click.option(
    "--db",
    "db_path",
    type=click.Path(path_type=Path),
    default=None,
    help="Path to the graph database (default: nearest .hdl-kgraph/graph.db).",
)
