import functools
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

FIXTURES_DIR = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="session")
def fixtures_dir() -> Path:
    """Directory containing the HDL fixture files used by parser tests."""
    return FIXTURES_DIR


class RefusesWal(sqlite3.Connection):
    """SQLite where the file system has no shared memory (#494): the request for
    WAL is no error, it is answered with the mode the database stays in."""

    def execute(self, sql: str, *args: Any) -> sqlite3.Cursor:
        if sql == "PRAGMA journal_mode = WAL":
            sql = "PRAGMA journal_mode = DELETE"
        return super().execute(sql, *args)


@pytest.fixture
def no_wal() -> Iterator[Callable[[], None]]:
    """No connection can enable WAL, on any platform, until the test calls this."""
    connect = functools.partial(sqlite3.connect, factory=RefusesWal)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sqlite3, "connect", connect)
        yield patch.undo
