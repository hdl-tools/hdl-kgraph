"""Shared rendering helpers for the CLI and the MCP server (issue #70).

Both surfaces turn graph records (dicts with enum/dataclass/tuple values) into
JSON. They used to do it independently — ``_json_default``/``_emit_json`` in
``cli/main.py`` and ``_jsonable``/``_page`` in ``mcp/server.py`` — so this
module holds the one implementation both import.
"""

from __future__ import annotations

import dataclasses
import enum
import json
import sqlite3
from pathlib import Path
from typing import Any

import click

from hdl_kgraph.cli._base import CliError
from hdl_kgraph.graph import summary
from hdl_kgraph.storage.sqlite_store import DatabaseUnreadableError, SchemaVersionError, SqliteStore

#: Recursive JSON-safe conversion (enums → value, dataclasses → dict, tuples and
#: sets → lists). This is the build-time summary writer's converter, so a
#: precomputed summary and a live MCP response are byte-identical.
jsonable = summary.jsonable


def json_default(value: Any) -> Any:
    """``json.dumps`` ``default`` hook for the CLI's text/JSON commands."""
    if isinstance(value, enum.Enum):
        return value.value
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        if any(f.metadata.get("omit_default") for f in dataclasses.fields(value)):
            return jsonable(value)  # leaves out what holds its default (#826)
        return dataclasses.asdict(value)
    return str(value)


#: Key of the :func:`note_database_warning` text in a JSON answer (#524).
DATABASE_WARNING = "database_warning"


def note_database_warning(db_path: Path) -> None:
    """Say on stderr, once per command, that an ``update`` of *db_path* did not
    finish or is running (#524), and keep it for :func:`emit_json`."""
    ctx = click.get_current_context(silent=True)
    if ctx is None or DATABASE_WARNING in ctx.meta:
        return
    try:
        warning = SqliteStore(db_path).unfinished_update_warning()
    except DatabaseUnreadableError as exc:
        raise CliError(str(exc)) from exc  # not every command reads the version first
    except (OSError, sqlite3.Error, SchemaVersionError):
        return  # unreadable: the command itself says so
    if warning is not None:
        ctx.meta[DATABASE_WARNING] = warning
        click.echo(f"warning: {warning}", err=True)


def with_database_warning(payload: Any, warning: str | None) -> Any:
    """*payload* with *warning* as its last key; a list or a scalar has no place
    for it and stays as it is."""
    if warning is None or not isinstance(payload, dict):
        return payload
    return {**payload, DATABASE_WARNING: warning}


def emit_json(payload: Any) -> None:
    """Print *payload* as indented JSON to stdout (the CLI ``--json`` convention),
    an object with what :func:`note_database_warning` found."""
    ctx = click.get_current_context(silent=True)
    if ctx is not None:
        payload = with_database_warning(payload, ctx.meta.get(DATABASE_WARNING))
    click.echo(json.dumps(payload, indent=2, default=json_default))


def page(items: list[Any], limit: int, offset: int, max_limit: int) -> dict[str, Any]:
    """The pagination envelope every list-returning MCP tool uses."""
    limit = max(1, min(limit, max_limit))
    offset = max(0, offset)
    chunk = items[offset : offset + limit]
    return {
        "total": len(items),
        "offset": offset,
        "count": len(chunk),
        "truncated": offset + len(chunk) < len(items),
        "items": jsonable(chunk),
    }
