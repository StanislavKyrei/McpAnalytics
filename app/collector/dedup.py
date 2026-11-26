"""Duplicates (concept «Что сохраняется и как помечается») -> `dup_of` = the earliest post.

A new post matches another post when one forwards the other (`fwd_from_chat_id` = the other's
channel `tg_id`, `fwd_from_msg_id` = its `msg_id`), or as a reprint: both texts at least
`MIN_CHARS` long after normalization (links, hashtags, emoji dropped), different channels, dates
within `dup_window_days`, pg_trgm `similarity >= dup_similarity` of the normalized texts.
The matches are resolved to their originals; the earliest (`date`, `id`) of them and the new
post becomes the original of all the others. `dup_of` always points at a post whose `dup_of`
is NULL (no chains), and the order of collection does not matter: a forward collected before
its source is marked when the source arrives.
"""

from collections.abc import Sequence

from psycopg import AsyncConnection

from app.common.state import get_state

# Concept: a reprint is "текст ≥ 200 символов после нормализации"; not a `state` key there.
MIN_CHARS = 200

LINKS_TAGS = r"(https?://|www\.|t\.me/)\S*|#\w+"
EMOJI = r"[←-⯿⃣️‍\U0001F000-\U0001FAFF]"


def _norm(col: str) -> str:
    """SQL expression: `col` without links, hashtags and emoji, whitespace collapsed."""
    return (
        f"btrim(regexp_replace(regexp_replace(regexp_replace({col}, '{LINKS_TAGS}', ' ', 'gi'),"
        f" '{EMOJI}', '', 'g'), '\\s+', ' ', 'g'))"
    )


# The new post's matches resolved to their originals (the post itself excluded): id, date and
# the new post's date. A post that already has `dup_of` (set earlier in its batch) is skipped.
MATCHES = f"""
WITH p AS (
  SELECT x.id, x.channel_id, x.msg_id, x.date, x.fwd_from_chat_id, x.fwd_from_msg_id, c.tg_id,
         {_norm("x.text")} AS norm
    FROM posts x JOIN channels c ON c.id = x.channel_id
   WHERE x.id = %(id)s AND x.dup_of IS NULL
), m AS (
  SELECT q.id, q.dup_of FROM p
    JOIN channels c ON c.tg_id = p.fwd_from_chat_id
    JOIN posts q ON q.channel_id = c.id AND q.msg_id = p.fwd_from_msg_id
  UNION
  SELECT q.id, q.dup_of FROM p
    JOIN posts q ON q.fwd_from_chat_id = p.tg_id AND q.fwd_from_msg_id = p.msg_id
  UNION
  SELECT q.id, q.dup_of FROM p
    JOIN posts q ON q.channel_id <> p.channel_id
     AND q.date BETWEEN p.date - make_interval(days => %(days)s)
                    AND p.date + make_interval(days => %(days)s)
     AND char_length(q.text) >= %(min)s
   WHERE char_length(p.norm) >= %(min)s
     AND char_length({_norm("q.text")}) >= %(min)s
     AND similarity({_norm("q.text")}, p.norm) >= %(sim)s
)
SELECT DISTINCT r.id, r.date, p.date FROM m JOIN posts r ON r.id = COALESCE(m.dup_of, m.id), p
 WHERE r.id <> p.id
"""

MERGE = """
UPDATE posts SET dup_of = %(orig)s
 WHERE id <> %(orig)s AND (id = ANY(%(group)s) OR dup_of = ANY(%(group)s))
"""


async def mark_dups(conn: AsyncConnection, post_ids: Sequence[int]) -> None:
    """Set `dup_of` for the given new posts and the posts they duplicate (see module doc)."""
    if not post_ids:
        return
    params = {
        "days": int(await get_state(conn, "dup_window_days")),
        "sim": float(await get_state(conn, "dup_similarity")),
        "min": MIN_CHARS,
    }
    for pid in post_ids:
        cur = await conn.execute(MATCHES, params | {"id": pid})
        rows = await cur.fetchall()
        if not rows:
            continue
        group = [(rows[0][2], pid), *((d, i) for i, d, _ in rows)]
        orig = min(group)[1]
        await conn.execute(MERGE, {"orig": orig, "group": [i for _, i in group]})
