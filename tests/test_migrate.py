"""Migration runner, pool and config. Migrations come from a temp directory; numbers 9xx
never collide with the real `db/migrations/` already applied to the template."""

from pathlib import Path

import psycopg
import pytest

from app.common import migrate as m
from app.common.config import load
from app.common.db import connect, make_pool

pytestmark = pytest.mark.anyio


def write(directory: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        (directory / name).write_text(text, encoding="utf-8")
    return directory


async def rows(url: str, query: str) -> list[tuple]:
    async with await connect(url) as conn:
        cur = await conn.execute(query)
        return await cur.fetchall()


async def test_applies_in_number_order(db_commit, tmp_path):
    d = write(
        tmp_path,
        {
            "910_c.sql": "INSERT INTO seen (name) VALUES ('c');",
            "901_a.sql": "CREATE TABLE seen (n serial, name text);"
            " INSERT INTO seen (name) VALUES ('a');",
            "902_b.sql": "INSERT INTO seen (name) VALUES ('b'); -- 100% literal",
            "notes.sql": "SELECT 1/0;",
            "903_x.txt": "SELECT 1/0;",
        },
    )
    async with await connect(db_commit) as conn:
        assert await m.pending(conn, d) == ["901_a.sql", "902_b.sql", "910_c.sql"]
    assert await m.migrate(db_commit, d) == ["901_a.sql", "902_b.sql", "910_c.sql"]
    assert await rows(db_commit, "SELECT name FROM seen ORDER BY n") == [("a",), ("b",), ("c",)]
    async with await connect(db_commit) as conn:
        assert await m.pending(conn, d) == []


async def test_rerun_has_no_effect(db_commit, tmp_path):
    d = write(tmp_path, {"901_a.sql": "CREATE TABLE once (x int); INSERT INTO once VALUES (1);"})
    assert await m.migrate(db_commit, d) == ["901_a.sql"]
    assert await m.migrate(db_commit, d) == []
    assert await rows(db_commit, "SELECT x FROM once") == [(1,)]
    write(tmp_path, {"902_b.sql": "INSERT INTO once VALUES (2);"})
    assert await m.migrate(db_commit, d) == ["902_b.sql"]
    assert await rows(db_commit, "SELECT x FROM once ORDER BY x") == [(1,), (2,)]


async def test_failed_migration_rolls_back_whole(db_commit, tmp_path):
    d = write(
        tmp_path,
        {
            "901_ok.sql": "CREATE TABLE ok (x int);",
            "902_bad.sql": "CREATE TABLE half (x int); INSERT INTO ok VALUES (1); SELECT 1/0;",
            "903_after.sql": "CREATE TABLE after (x int);",
        },
    )
    with pytest.raises(psycopg.errors.DivisionByZero):
        await m.migrate(db_commit, d)
    assert await rows(db_commit, "SELECT to_regclass('half'), to_regclass('after')") == [
        (None, None)
    ]
    assert await rows(db_commit, "SELECT count(*) FROM ok") == [(0,)]
    async with await connect(db_commit) as conn:
        assert await m.pending(conn, d) == ["902_bad.sql", "903_after.sql"]
        # The lock was released: another session can take it at once.
        cur = await conn.execute("SELECT pg_try_advisory_lock(%s)", (m.LOCK_ID,))
        assert await cur.fetchone() == (True,)


async def test_creates_schema_migrations_itself(db_commit, tmp_path):
    d = write(tmp_path, {"901_a.sql": "CREATE TABLE a (x int);"})
    async with await connect(db_commit, autocommit=True) as conn:
        await conn.execute("DROP TABLE schema_migrations")
        assert await m.pending(conn, d) == ["901_a.sql"]
    assert await m.migrate(db_commit, d) == ["901_a.sql"]
    assert await rows(db_commit, "SELECT version, name FROM schema_migrations") == [
        (901, "901_a.sql")
    ]


async def test_template_is_migrated_with_real_migrations(db):
    cur = await db.execute("SELECT name FROM schema_migrations ORDER BY version")
    assert [r[0] for r in await cur.fetchall()] == [p.name for _, p in m.files()]
    assert await m.pending(db) == []


def test_duplicate_number_is_rejected(tmp_path):
    d = write(tmp_path, {"901_a.sql": "", "901_b.sql": ""})
    with pytest.raises(ValueError, match="Duplicate migration number 901"):
        m.files(d)


async def test_pool_and_connect(db_commit):
    async with make_pool(db_commit) as pool, pool.connection() as conn:
        cur = await conn.execute("SELECT 1")
        assert await cur.fetchone() == (1,)


async def test_pool_replaces_dead_connection(db_commit):
    """N41: an idle connection killed on the server (DB restart) is not handed out."""
    async with make_pool(db_commit) as pool:
        async with pool.connection() as conn:
            pid = conn.info.backend_pid
        async with await connect(db_commit, autocommit=True) as admin:
            cur = await admin.execute("SELECT pg_terminate_backend(%s, 5000)", (pid,))
            assert await cur.fetchone() == (True,)
        async with pool.connection() as conn:
            cur = await conn.execute("SELECT 1")
            assert await cur.fetchone() == (1,)
            assert conn.info.backend_pid != pid


def test_config_from_env():
    cfg = load({"DATABASE_URL": "postgresql://u:secret@h/d", "TG_API_ID": "123", "TG_API_HASH": ""})
    assert (cfg.tg_api_id, cfg.tg_api_hash, cfg.healthcheck_url) == (123, None, None)
    assert "secret" not in repr(cfg)
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        load({})
    with pytest.raises(RuntimeError, match="TG_API_ID"):
        load({"DATABASE_URL": "x", "TG_API_ID": "abc"})
