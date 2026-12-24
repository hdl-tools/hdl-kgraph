import functools
import os
import sqlite3
import zlib
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def shard_of(nodeid: str, count: int) -> int:
    """Which of *count* shards (from 1) runs the test *nodeid*. Its name alone
    decides, so that every test is in one shard whatever order pytest finds them in."""
    return zlib.crc32(nodeid.encode()) % count + 1


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """``TEST_SHARD=2/4`` runs the second of four parts of the tests (CI on Windows)."""
    if not (shard := os.environ.get("TEST_SHARD")):
        return
    index, _, count = shard.partition("/")
    if not (index.isdecimal() and count.isdecimal() and 1 <= int(index) <= int(count)):
        raise pytest.UsageError(f"TEST_SHARD is k/n with k from 1 to n, not {shard!r}")
    parts: dict[bool, list[pytest.Item]] = {True: [], False: []}
    for item in items:
        parts[shard_of(item.nodeid, int(count)) == int(index)].append(item)
    config.hook.pytest_deselected(items=parts[False])
    items[:] = parts[True]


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
