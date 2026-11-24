"""Forward-only SQL migrations: `db/migrations/NNN_name.sql`, each in its own transaction.

Runs under advisory lock 7301, records applied versions in `schema_migrations`
(created here if missing). Files must not contain BEGIN/COMMIT.
`python -m app.common.migrate` applies pending migrations to `DATABASE_URL`.
"""

import asyncio
import logging
import re
from pathlib import Path

from psycopg import AsyncConnection

from app.common.db import connect

LOCK_ID = 7301
MIGRATIONS = Path(__file__).resolve().parents[2] / "db" / "migrations"
NAME = re.compile(r"^(\d{3})_\w+\.sql$")

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS schema_migrations (
  version    int PRIMARY KEY,
  name       text NOT NULL,
  applied_at timestamptz NOT NULL DEFAULT now()
)
"""

log = logging.getLogger(__name__)


def files(directory: Path = MIGRATIONS) -> list[tuple[int, Path]]:
    """`(version, path)` of migration files in version order; other files are ignored."""
    found: dict[int, Path] = {}
    for path in sorted(directory.glob("*.sql")):
        m = NAME.match(path.name)
        if not m:
            continue
        version = int(m.group(1))
        if version in found:
            raise ValueError(
                f"Duplicate migration number {m.group(1)}: {found[version].name}, {path.name}. "
                "Renumber the new file."
            )
        found[version] = path
    return sorted(found.items())


async def pending(conn: AsyncConnection, directory: Path = MIGRATIONS) -> list[str]:
    """Names of migration files not applied yet; read-only (the collector waits until empty)."""
    cur = await conn.execute("SELECT to_regclass('schema_migrations') IS NOT NULL")
    row = await cur.fetchone()
    done: set[int] = set()
    if row and row[0]:
        cur = await conn.execute("SELECT version FROM schema_migrations")
        done = {r[0] for r in await cur.fetchall()}
    return [path.name for version, path in files(directory) if version not in done]


async def migrate(url: str | None = None, directory: Path = MIGRATIONS) -> list[str]:
    """Apply pending migrations in order; return the applied file names.

    A failing file is rolled back whole and its error propagates; earlier files stay applied.
    """
    applied: list[str] = []
    async with await connect(url, autocommit=True) as conn:
        await conn.execute("SELECT pg_advisory_lock(%s)", (LOCK_ID,))
        try:
            await conn.execute(CREATE_TABLE)
            todo = set(await pending(conn, directory))
            for version, path in files(directory):
                if path.name not in todo:
                    continue
                async with conn.transaction():
                    await conn.execute(path.read_text(encoding="utf-8"))
                    await conn.execute(
                        "INSERT INTO schema_migrations (version, name) VALUES (%s, %s)",
                        (version, path.name),
                    )
                log.info("migration applied: %s", path.name)
                applied.append(path.name)
        finally:
            await conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_ID,))
    return applied


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    done = asyncio.run(migrate())
    log.info("migrations up to date (%d applied now)", len(done))
