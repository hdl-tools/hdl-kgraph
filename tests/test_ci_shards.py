"""The Windows jobs of CI share the tests between them; none may be lost."""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
SAMPLE = """
import pytest

@pytest.mark.parametrize("n", range(40))
def test_number(n):
    pass
"""


def _run(folder: Path, shard: str) -> subprocess.CompletedProcess[str]:
    (folder / "conftest.py").write_text((ROOT / "tests" / "conftest.py").read_text("utf-8"))
    (folder / "test_sample.py").write_text(SAMPLE)
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-v", "--rootdir=.", "."],
        cwd=folder,
        env={**os.environ, "TEST_SHARD": shard},
        capture_output=True,
        text=True,
    )


def test_every_test_runs_in_exactly_one_shard(tmp_path: Path) -> None:
    ran = [
        re.findall(r"test_number\[(\d+)\] PASSED", _run(tmp_path, f"{k}/3").stdout)
        for k in (1, 2, 3)
    ]
    assert all(ran)
    assert sorted(int(n) for part in ran for n in part) == list(range(40))


def test_no_shard_runs_everything(tmp_path: Path) -> None:
    assert "40 passed" in _run(tmp_path, "").stdout


@pytest.mark.parametrize("shard", ["0/4", "5/4", "4", "a/b"])
def test_a_shard_that_does_not_exist_is_an_error(tmp_path: Path, shard: str) -> None:
    done = _run(tmp_path, shard)
    assert done.returncode == pytest.ExitCode.USAGE_ERROR
    assert "TEST_SHARD is k/n" in done.stdout + done.stderr


def test_ci_starts_every_shard() -> None:
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text("utf-8")
    shards = re.findall(r"os: windows-latest,.*shard: (\d+)/(\d+)", workflow)
    assert len(shards) > 1
    assert [int(k) for k, _ in shards] == list(range(1, len(shards) + 1))
    assert {int(n) for _, n in shards} == {len(shards)}
