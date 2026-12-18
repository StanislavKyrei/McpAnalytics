"""`mark_read`: move the read marks forward and save the digest (concept «MCP server» →
«`mark_read`»).

    OK: 27 channels advanced, 212 posts marked read, digest #41 saved

Marks (reader 1) come from a `fetch_new` cursor (each channel's msg_id, at most its newest
post; a `channel_posts` cursor → `bad_cursor`) or from `before_date` (each `active`/`error`
channel's newest post dated before it, the channels `status` counts); `group` limits both.
`read_until_id` only moves forward. "Posts marked read" = the posts `status` counted as unread
in the newly read ranges (albums once; no ads, deleted or hidden duplicates; by a cursor, a
duplicate is hidden as in its `fetch_new` reading: A12), counted in the
same statement as the update, before it. A digest equal to a saved one is not saved again, so a
repeated call changes nothing; parallel repeats wait on the reader row (`READER_LOCK`).
"""

from psycopg import AsyncConnection

from app.common.cursor import read_cursor
from app.common.dates import local_tz, parse_local
from app.mcp.errors import ToolError, tool_errors
from app.mcp.formatters import ok
from app.mcp.tools.fetch_new import _selected
from app.mcp.tools.status import DUP_HIDDEN, POST_KEY, READABLE, READER

# One statement: every part sees read_state before the update, so the count is of the posts
# that were unread. A cursor mark above a channel's newest post is lowered to it, so a forged or
# stale cursor cannot pre-mark posts that have not arrived yet; `LEAST` ignores NULL, so a channel
# without posts counts as newest 0 and is not moved (N13). `before_date` moves only `READABLE`
# channels (N6, N8); the cursor branch is not filtered (it holds `fetch_new` channels). Its mark is
# the channel's last post dated before the date, one backward step of `posts_ch_date_idx` per
# channel (N27): a channel's msg_id grows with the date. `grouped` = the channels of `group`;
# `only` = the filter of the cursor's reading for `DUP_HIDDEN` (A12: a duplicate counts as
# `fetch_new` showed it), NULL for `before_date` and a cursor issued before P5.
ADVANCE = f"""
WITH wanted AS (
  SELECT k.channel_id,
         LEAST(k.mark, COALESCE(
           (SELECT max(p.msg_id) FROM posts p WHERE p.channel_id = k.channel_id), 0)) AS mark
  FROM unnest(%(ids)s::bigint[], %(marks)s::bigint[]) AS k(channel_id, mark)
  UNION ALL
  SELECT c.id, l.msg_id FROM channels c
  CROSS JOIN LATERAL (
    SELECT p.msg_id FROM posts p
    WHERE p.channel_id = c.id AND p.date < %(before)s::timestamptz
    ORDER BY p.date DESC, p.msg_id DESC LIMIT 1
  ) l
  WHERE {READABLE}
),
target AS (
  SELECT w.channel_id, COALESCE(r.read_until_id, 0) AS old, w.mark AS new
  FROM wanted w JOIN channels c ON c.id = w.channel_id
  LEFT JOIN read_state r ON r.channel_id = w.channel_id AND r.reader_id = %(reader)s
  WHERE w.mark > COALESCE(r.read_until_id, 0)
    AND (%(grouped)s::bigint[] IS NULL OR w.channel_id = ANY(%(grouped)s::bigint[]))
),
moved AS (
  INSERT INTO read_state (reader_id, channel_id, read_until_id)
  SELECT %(reader)s, channel_id, new FROM target
  ON CONFLICT (reader_id, channel_id) DO UPDATE
    SET read_until_id = EXCLUDED.read_until_id, updated_at = now()
    WHERE read_state.read_until_id < EXCLUDED.read_until_id
  RETURNING channel_id
)
SELECT (SELECT count(*) FROM moved),
       (SELECT count(DISTINCT (p.channel_id, {POST_KEY}))
        FROM posts p JOIN target t ON t.channel_id = p.channel_id
        WHERE p.msg_id > t.old AND p.msg_id <= t.new
          AND p.deleted_at IS NULL AND NOT p.is_ad AND NOT {DUP_HIDDEN})
"""


# Serializes the digest saves of one reader (S11): a parallel repeat waits, then finds the first
# one. `FOR NO KEY UPDATE` does not block the `FOR KEY SHARE` foreign key checks of inserts.
READER_LOCK = "SELECT 1 FROM readers WHERE id = %s FOR NO KEY UPDATE"


async def _save_digest(conn: AsyncConnection, text: str, scope: str, posts: int) -> int:
    """Id of the digest `text` of reader 1: an equal saved one (a repeated call) or a new one."""
    await conn.execute(READER_LOCK, (READER,))
    cur = await conn.execute(
        "SELECT id FROM digests WHERE reader_id = %s AND text = %s ORDER BY id DESC LIMIT 1",
        (READER, text),
    )
    row = await cur.fetchone()
    if row is None:
        cur = await conn.execute(
            "INSERT INTO digests (reader_id, scope, posts_count, text)"
            " VALUES (%s, %s, %s, %s) RETURNING id",
            (READER, scope, posts, text),
        )
        row = await cur.fetchone()
    return row[0]


@tool_errors
async def mark_read(
    conn: AsyncConnection,
    cursor: str | None = None,
    before_date: str | None = None,
    group: str | None = None,
    digest: str | None = None,
    scope: str | None = None,
) -> str:
    """After the digest: marks read up to the last fetch_new cursor, or all before before_date
    (optionally one group), and saves the digest. Marks only move forward; repeats are safe."""
    if bool(cursor) == bool(before_date):
        raise ToolError(
            "bad_args",
            "pass exactly one of cursor and before_date",
            "Pass the last fetch_new cursor, or a date like 2026-11-24 to skip older posts",
        )
    read = read_cursor(cursor, "new")
    before = parse_local(before_date, await local_tz(conn), "before_date") if before_date else None
    only = read.channels if read.channels is not None else await _selected(conn, read.group, None)
    cur = await conn.execute(
        ADVANCE,
        {
            "reader": READER,
            "ids": list(read.marks),
            "marks": list(read.marks.values()),
            "before": before,
            "grouped": await _selected(conn, group, None),
            "only": only,
        },
    )
    channels, posts = await cur.fetchone()
    parts = [f"{channels} channels advanced", f"{posts} posts marked read"]
    text = (digest or "").strip()
    if text:
        label = (scope or "").strip() or (group or "").strip() or "all"
        parts.append(f"digest #{await _save_digest(conn, text, label, posts)} saved")
    return ok(*parts)
