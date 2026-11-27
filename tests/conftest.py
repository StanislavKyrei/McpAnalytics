"""Shared fixtures: temp databases per test process, rollback/commit DB fixtures, snapshots.

Every test process (or xdist worker) gets its own databases, created through
`TEST_ADMIN_URL` and dropped `WITH (FORCE)` at the end; the working database is never touched.
"""

import asyncio
import os
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from app.common.migrate import migrate

SNAPSHOTS = Path(__file__).parent / "snapshots"
PREFIX = f"test_{os.environ.get('PYTEST_XDIST_WORKER', 'main')}_{os.getpid()}"


def _admin_url() -> str:
    url = os.environ.get("TEST_ADMIN_URL")
    if not url:
        pytest.fail("TEST_ADMIN_URL is not set. Run tests in the dev container.", pytrace=False)
    return url


def _create_db(name: str, template: str | None = None) -> str:
    query = sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name))
    if template:
        query += sql.SQL(" TEMPLATE {}").format(sql.Identifier(template))
    with psycopg.connect(_admin_url(), autocommit=True) as conn:
        conn.execute(query)
    return make_conninfo(_admin_url(), dbname=name)


def _drop_db(name: str) -> None:
    with psycopg.connect(_admin_url(), autocommit=True) as conn:
        conn.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
        )


@pytest.fixture(scope="session")
def db_template() -> Iterator[str]:
    """Database of this process migrated by the runner; then nobody connects, clones copy it."""
    name = f"{PREFIX}_tpl"
    url = _create_db(name)
    try:
        asyncio.run(migrate(url))
        yield url
    finally:
        _drop_db(name)


@pytest.fixture(scope="session")
def db_url(db_template: str) -> Iterator[str]:
    """Database of this process used by `db`; every test leaves it unchanged."""
    name = PREFIX
    url = _create_db(name, template=f"{PREFIX}_tpl")
    try:
        yield url
    finally:
        _drop_db(name)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def db(db_url: str, anyio_backend: str) -> AsyncIterator[psycopg.AsyncConnection]:
    """Connection inside one transaction, rolled back after the test."""
    conn = await psycopg.AsyncConnection.connect(db_url)
    try:
        yield conn
    finally:
        await conn.rollback()
        await conn.close()


@pytest.fixture
def db_commit(db_template: str) -> Iterator[str]:
    """URL of a fresh database cloned from the template, dropped after the test.

    For code that commits, opens its own connections or pool, or uses LISTEN/NOTIFY.
    """
    name = f"{PREFIX}_commit"
    url = _create_db(name, template=f"{PREFIX}_tpl")
    try:
        yield url
    finally:
        _drop_db(name)


@pytest.fixture
def snapshot() -> Callable[[str, str], None]:
    """`snapshot(name, text)` compares text with `tests/snapshots/<name>.txt`.

    `UPDATE_SNAPSHOTS=1` writes the file instead; a missing file fails the test.
    """

    def check(name: str, text: str) -> None:
        path = SNAPSHOTS / f"{name}.txt"
        if os.environ.get("UPDATE_SNAPSHOTS") == "1":
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
            return
        if not path.exists():
            pytest.fail(f"Snapshot {path.name} is missing. Rerun with UPDATE_SNAPSHOTS=1.")
        assert text == path.read_text(encoding="utf-8")

    return check


@pytest.fixture
def small_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    """Lift `state.PAGE_MIN` so a test pages a little data with a tiny `page_chars` (N34)."""
    monkeypatch.setattr("app.common.state.PAGE_MIN", 0)
