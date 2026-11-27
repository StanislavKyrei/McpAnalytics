"""Collector writes to the DB: posts upsert (new posts: ads and duplicates marked), collection
progress, channel errors, usernames, `state.last_pass`. Every function takes a connection;
the caller owns the transaction.
"""

from collections.abc import Iterable
from datetime import UTC, datetime

from psycopg import AsyncConnection

from app.collector.ads import is_ad
from app.collector.dedup import mark_dups
from app.collector.normalize import Post
from app.common.state import set_state

# A rerun updates text and counters only; dup_of, is_ad, edited_at, deleted_at stay
# (is_ad of an edited text: recheck). `old` in RETURNING needs PG 18.
UPSERT_POST = """
INSERT INTO posts (channel_id, msg_id, grouped_id, date, text, media_kind, views, forwards,
                   views_updated_at, fwd_from_chat_id, fwd_from_msg_id, is_ad)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now(), %s, %s, %s)
ON CONFLICT (channel_id, msg_id) DO UPDATE SET
  text = EXCLUDED.text,
  media_kind = EXCLUDED.media_kind,
  views = EXCLUDED.views,
  forwards = EXCLUDED.forwards,
  views_updated_at = EXCLUDED.views_updated_at
RETURNING id, old.id IS NULL
"""


async def upsert_posts(conn: AsyncConnection, channel_id: int, posts: Iterable[Post]) -> int:
    """Insert or refresh posts by (`channel_id`, `msg_id`); returns how many are new.

    New posts get `is_ad` from their text, then `dup_of` (`dedup.mark_dups`).
    """
    new: list[int] = []
    for p in posts:
        cur = await conn.execute(
            UPSERT_POST,
            (
                channel_id,
                p.msg_id,
                p.grouped_id,
                p.date,
                p.text,
                p.media_kind,
                p.views,
                p.forwards,
                p.fwd_from_chat_id,
                p.fwd_from_msg_id,
                is_ad(p.text),
            ),
        )
        row = await cur.fetchone()
        if row and row[1]:
            new.append(row[0])
    await mark_dups(conn, new)
    return len(new)


async def advance_collected(conn: AsyncConnection, channel_id: int, msg_id: int) -> None:
    """Move `last_collected_id` up to `msg_id`; never back."""
    await conn.execute(
        "UPDATE channels SET last_collected_id = GREATEST(last_collected_id, %s) WHERE id = %s",
        (msg_id, channel_id),
    )


async def set_channel_error(
    conn: AsyncConnection, channel_id: int, error: str | None, status: str | None = None
) -> None:
    """Record (or clear with `None`) the channel's error; `status` changes it too if given.

    `error` must be a fixed text or a class name: never an invite hash or a foreign message.
    """
    await conn.execute(
        "UPDATE channels SET error = %s, status = COALESCE(%s, status) WHERE id = %s",
        (error, status, channel_id),
    )


async def update_username(conn: AsyncConnection, channel_id: int, username: str | None) -> None:
    """Set the current username; a replaced one goes to `old_usernames` (once; case ignored)."""
    await conn.execute(
        """
        UPDATE channels SET
          old_usernames = CASE
            WHEN username IS NOT NULL
             AND lower(username) IS DISTINCT FROM lower(%(new)s)
             AND NOT username = ANY (old_usernames)
            THEN old_usernames || username
            ELSE old_usernames END,
          username = %(new)s
        WHERE id = %(id)s
        """,
        {"new": username, "id": channel_id},
    )


async def write_last_pass(
    conn: AsyncConnection,
    at: datetime,
    new_posts: int,
    errors: dict[str, str],
    fatal: str | None = None,
    net: bool = False,
) -> None:
    """`state.last_pass` = {at: ISO 8601 UTC, new_posts, errors: {channel: error text}}.

    A failed pass (connect or session probe) adds `fatal` = the exception class name, and
    `net: true` if it was a network failure; others lack both keys.
    """
    value = {"at": at.astimezone(UTC).isoformat(), "new_posts": new_posts, "errors": errors}
    if fatal is not None:
        value["fatal"] = fatal
        if net:
            value["net"] = True
    await set_state(conn, "last_pass", value)
