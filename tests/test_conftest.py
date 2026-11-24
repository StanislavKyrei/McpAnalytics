from pathlib import Path

import psycopg
import pytest

pytestmark = pytest.mark.anyio


async def test_db_is_temp_and_uncommitted(db, db_url):
    cur = await db.execute("SELECT current_database()")
    (name,) = await cur.fetchone()
    assert name.startswith("test_") and name != "tgreader"
    await db.execute("CREATE TABLE t (x int)")
    async with await psycopg.AsyncConnection.connect(db_url) as other:
        cur = await other.execute("SELECT to_regclass('t')")
        assert await cur.fetchone() == (None,)


@pytest.mark.parametrize("run", [1, 2])
async def test_db_commit_is_fresh_and_commits(db_commit, db_url, run):
    async with await psycopg.AsyncConnection.connect(db_commit, autocommit=True) as conn:
        await conn.execute("CREATE TABLE t (x int)")  # fails if a previous test left it
        await conn.execute("INSERT INTO t VALUES (1)")
    async with await psycopg.AsyncConnection.connect(db_commit) as other:
        cur = await other.execute("SELECT x FROM t")
        assert await cur.fetchall() == [(1,)]
    assert db_commit != db_url


def test_snapshot_matches(snapshot, monkeypatch):
    monkeypatch.delenv("UPDATE_SNAPSHOTS", raising=False)
    snapshot("conftest_sample", "line one\nline two\n")
    with pytest.raises(AssertionError):
        snapshot("conftest_sample", "line one\n")
    with pytest.raises(pytest.fail.Exception, match="missing"):
        snapshot("conftest_no_such_file", "x")


def test_snapshot_update_writes_file(snapshot, monkeypatch):
    path = Path(__file__).parent / "snapshots" / "conftest_written.txt"
    monkeypatch.setenv("UPDATE_SNAPSHOTS", "1")
    try:
        snapshot("conftest_written", "new\n")
        assert path.read_bytes() == b"new\n"
    finally:
        path.unlink(missing_ok=True)
