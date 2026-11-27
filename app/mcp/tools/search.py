"""`search`: posts by words (concept «MCP-сервер» → «`get_posts`, `channel_posts`, `search`»).

    found 57 · shown 1–20 · left 37 · next offset=20
    [econ_x/4512] 2026-11-24 14:05
    ЦБ сохранил **ставку** на уровне 21%, а рубль укрепился. Аналитики ждали снижения …
    [c/1234567890/45] 2026-10-02 09:30 · Китай вблизи · fuzzy
    Набиуллина говорит о паузе до весны.

Full text search with `websearch_to_tsquery` ("phrase", `OR`, `-word`) in the `russian`
configuration: it stems Cyrillic words with the Russian and Latin words with the English
Snowball dictionary, so one query covers both languages and `-word` stays exact (OR-ing an
`english` query would let an inflected Russian word escape its minus). Rank = `ts_rank` /
age factor (`FRESH_DAYS`). Fewer than `FUZZY_BELOW` hits → trigram matches (`<%`, the
`pg_trgm.word_similarity_threshold`) of the query's words follow, marked `fuzzy`. Ads are
left out; an album is one result with the ref of its first part; deleted posts are marked.
"""

import re
from datetime import UTC, datetime

from psycopg import AsyncConnection

from app.common.dates import local_tz, parse_local
from app.common.refs import ref_of
from app.common.state import get_state
from app.mcp.errors import ToolError, tool_errors
from app.mcp.formatters import SEP, Page, post_block, post_head
from app.mcp.tools.fetch_new import _selected
from app.mcp.tools.posts import MIN_BLOCK
from app.mcp.tools.status import NAME, POST_KEY

FUZZY_BELOW = 3  # concept: fewer exact hits than this → add trigram matches
# A post FRESH_DAYS old ranks at half of a new one with the same text, 2·FRESH_DAYS at a third
# (the concept has no `state` key for it).
FRESH_DAYS = 30
HEADLINE = (
    'StartSel=**, StopSel=**, MaxWords=25, MinWords=10, MaxFragments=2, FragmentDelimiter=" … "'
)

# All hits (exact, then fuzzy if too few) in rank order; one row with NULLs past the end, so
# `total` is always there. An album is one hit (its best part), shown by its first msg_id.
# `base` is NOT MATERIALIZED (A4): used twice it would be computed in full, so `tsv @@` and
# `<%` would run past `posts_tsv_idx` and `posts_trgm_idx`; inlined, each branch reads its index.
SEARCH = f"""
WITH s AS (
  SELECT websearch_to_tsquery('russian', %(query)s) AS q,
         websearch_to_tsquery('russian', NULLIF(%(neg)s, '')) AS neg
),
base AS NOT MATERIALIZED (
  SELECT p.id, p.channel_id, p.msg_id, p.grouped_id, p.date, p.text, p.tsv,
         p.deleted_at IS NOT NULL AS deleted, {POST_KEY} AS key,
         1 + GREATEST(EXTRACT(epoch FROM %(now)s - p.date), 0)::float8 / 86400 / %(fresh)s
           AS age
  FROM posts p
  WHERE NOT p.is_ad
    AND (%(only)s::bigint[] IS NULL OR p.channel_id = ANY(%(only)s::bigint[]))
    AND (%(since)s::timestamptz IS NULL OR p.date >= %(since)s)
    AND (%(until)s::timestamptz IS NULL OR p.date < %(until)s)
),
exact AS (
  SELECT DISTINCT ON (b.channel_id, b.key)
         b.*, false AS fuzzy, ts_rank(b.tsv, s.q) / b.age AS score
  FROM base b, s WHERE b.tsv @@ s.q
  ORDER BY b.channel_id, b.key, score DESC
),
fuzzy AS (
  SELECT DISTINCT ON (b.channel_id, b.key)
         b.*, true AS fuzzy, word_similarity(%(words)s, b.text) / b.age AS score
  FROM base b, s
  WHERE (SELECT count(*) FROM exact) < %(below)s AND %(words)s <%% b.text
    AND NOT COALESCE(b.tsv @@ s.neg, false)
    AND NOT EXISTS (SELECT 1 FROM exact e WHERE e.channel_id = b.channel_id AND e.key = b.key)
  ORDER BY b.channel_id, b.key, score DESC
),
hits AS (SELECT * FROM exact UNION ALL SELECT * FROM fuzzy),
page AS (
  SELECT * FROM hits ORDER BY fuzzy, score DESC, id DESC LIMIT %(limit)s OFFSET %(offset)s
)
SELECT (SELECT count(*) FROM hits), c.username, c.tg_id, {NAME},
       COALESCE((SELECT min(a.msg_id) FROM posts a
                 WHERE a.channel_id = h.channel_id AND a.grouped_id = h.grouped_id), h.msg_id),
       h.date, h.deleted, h.fuzzy, ts_headline('russian', h.text, s.q, %(headline)s)
FROM s LEFT JOIN page h ON true LEFT JOIN channels c ON c.id = h.channel_id
ORDER BY h.fuzzy, h.score DESC, h.id DESC
"""


def _fuzzy_terms(query: str) -> tuple[str, str]:
    """The query's plain words (for trigrams) and its `-word`s joined with ` OR `."""
    words, neg = [], []
    for w in re.split(r"[\s\"]+", query):
        if w.startswith("-") and len(w) > 1:
            neg.append(w[1:])
        elif w and w != "-" and w.lower() != "or":
            words.append(w)
    return " ".join(words), " OR ".join(neg)


def _header(total: int, offset: int, shown: int) -> str:
    """`found 57 · shown 21–40 · left 17 · next offset=40`."""
    left = max(total - offset - shown, 0)
    parts = [f"found {total}", f"shown {offset + 1}–{offset + shown}" if shown else "shown 0"]
    parts.append(f"left {left}")
    return SEP.join(parts + ([f"next offset={offset + shown}"] if left else []))


async def render(
    conn: AsyncConnection,
    now: datetime,
    query: str,
    channels: list[str] | None = None,
    group: str | None = None,
    since: str | None = None,
    until: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> str:
    """The answer at the UTC moment `now` (the freshness of the rank depends on it)."""
    if not query.strip():
        raise ToolError("bad_args", "query is empty", "Pass words to search for")
    if limit < 1 or offset < 0:
        raise ToolError(
            "bad_args", f"limit={limit}, offset={offset}", "Pass limit from 1 and offset from 0"
        )
    only = await _selected(conn, group, channels)
    tz = await local_tz(conn)
    start = parse_local(since, tz, "since") if since else None
    end = parse_local(until, tz, "until") if until else None
    if start and end and start >= end:
        raise ToolError("bad_args", "since is not before until", "Pass since earlier than until")

    page_chars = await get_state(conn, "page_chars")
    words, neg = _fuzzy_terms(query)
    args = {
        "query": query,
        "neg": neg,
        "words": words,
        "now": now,
        "fresh": FRESH_DAYS,
        "below": FUZZY_BELOW,
        "only": only,
        "since": start,
        "until": end,
        "limit": min(limit, page_chars // MIN_BLOCK),  # no more can fit
        "offset": offset,
        "headline": HEADLINE,
    }
    rows = await (await conn.execute(SEARCH, args)).fetchall()
    total = rows[0][0]
    hits = [r for r in rows if r[4] is not None]
    page = Page(page_chars, _header(total, offset, len(hits)))
    for _, username, tg_id, name, msg_id, date, deleted, fuzzy, snippet in hits:
        notes = [name] if username is None else []  # else the ref names the channel
        notes += ["fuzzy"] * fuzzy + ["deleted"] * deleted
        head = post_head(ref_of(username, tg_id, msg_id), date, tz, notes=notes, full_date=True)
        if not page.add(post_block(head, " ".join(snippet.split()))):
            break
    return "\n".join([_header(total, offset, page.posts), *page.blocks])


@tool_errors
async def search(
    conn: AsyncConnection,
    query: str,
    channels: list[str] | None = None,
    group: str | None = None,
    since: str | None = None,
    until: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> str:
    """Posts by words, Russian or English: "a phrase", OR, -word; best and newest first, no ads.
    since <= date < until (2026-11-24). Few hits add fuzzy ones; more: call with next offset."""
    return await render(
        conn, datetime.now(UTC), query, channels, group, since, until, limit, offset
    )
