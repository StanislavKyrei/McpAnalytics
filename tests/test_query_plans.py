"""Plans of the heavy SQL constants on ~50 000 posts in 30 channels (recipe 8): none reads all
of `posts` (`Seq Scan on posts`; the small tables may be scanned). Plain `EXPLAIN` after
`ANALYZE`, inside the rolled-back `db` transaction: nothing runs, the writing statements
(`MERGE`, `ADVANCE`) included. A full scan here → change the query, never `enable_seqscan`."""

from datetime import UTC, datetime, timedelta

import pytest

from app.collector.dedup import MATCHES, MERGE, MIN_CHARS, THRESHOLD
from app.common.state import DEFAULTS
from app.mcp.calllog import USED
from app.mcp.tools.channels import LIST
from app.mcp.tools.fetch_new import CAPTION, FRESH, LINKS
from app.mcp.tools.mark_read import ADVANCE
from app.mcp.tools.posts import ALSO
from app.mcp.tools.search import FRESH_DAYS, FUZZY_BELOW, HEADLINE, SEARCH
from app.mcp.tools.status import GAPS, READER, UNREAD

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 11, 25, 5, 12, tzinfo=UTC)
CHANNELS = 30
POSTS = 50_000
UNREAD_PER_CHANNEL = 40

# 30 channels (26 `active`, 2 `error`, a `paused`, a `new`); posts round-robin over them, one a
# minute back from NOW: msg_id 1..~1667 per channel, albums of two, some ads and deleted posts,
# texts of ~230 chars from a few repeated words and md5 parts (shared by posts with the same
# `i % 1000`) and the rare word «Мелитополь» (every 500th post), so trigram and full-text lookups
# have both frequent and rare terms; every 20th msg_id is a duplicate, read marks leave 40 unread.
FILL = f"""
INSERT INTO channels (tg_id, username, status, member)
SELECT 7000 + n, 'plan_' || n,
       CASE WHEN n < 26 THEN 'active' WHEN n < 28 THEN 'error' WHEN n = 28 THEN 'paused'
            ELSE 'new' END,
       true
FROM generate_series(0, {CHANNELS - 1}) n;

INSERT INTO channel_groups (channel_id, grp)
SELECT id, CASE WHEN id % 2 = 0 THEN 'Экономика' ELSE 'Война' END
FROM channels WHERE username LIKE 'plan_%';

WITH ch AS (
  SELECT id, row_number() OVER (ORDER BY id) - 1 AS n FROM channels WHERE username LIKE 'plan_%'
)
INSERT INTO posts (channel_id, msg_id, grouped_id, date, text, media_kind, views, is_ad,
                   deleted_at)
SELECT ch.id, i / {CHANNELS} + 1,
       CASE WHEN (i / {CHANNELS}) % 10 IN (1, 2) THEN i / {CHANNELS} / 10 END,
       TIMESTAMPTZ '{NOW.isoformat()}' - make_interval(mins => {POSTS} - i),
       (ARRAY['санкции', 'нефть', 'выборы', 'ракеты', 'инфляция', 'рубль', 'фронт', 'газ',
              'бюджет', 'ставка', 'переговоры', 'дроны'])[1 + i % 12]
         || ' и ' || (ARRAY['Москва', 'Киев', 'Вашингтон', 'Пекин', 'Брюссель'])[1 + i % 5]
         || '. Подробности в нашем канале, подписывайтесь и читайте дальше. '
         || md5(i::text) || ' ' || md5((i % 1000)::text) || ' '
         || md5((i % 3000)::text) || ' ' || md5((i % 7)::text)
         || CASE WHEN i % 500 = 0 THEN ' Мелитополь' ELSE '' END,
       CASE WHEN i % 4 = 0 THEN 'photo' END,
       1000 + i % 500,
       (i / {CHANNELS}) % 37 = 0,
       CASE WHEN (i / {CHANNELS}) % 101 = 0 THEN TIMESTAMPTZ '{NOW.isoformat()}' END
FROM generate_series(0, {POSTS - 1}) i JOIN ch ON ch.n = i % {CHANNELS};

-- Every 20th post repeats the previous post of the next channel (no chains: msg_id - 1 is
-- never a multiple of 20).
WITH ch AS (
  SELECT id, row_number() OVER (ORDER BY id) - 1 AS n FROM channels WHERE username LIKE 'plan_%'
)
UPDATE posts d SET dup_of = o.id
FROM ch cd, ch co, posts o
WHERE cd.id = d.channel_id AND co.n = (cd.n + 1) % {CHANNELS}
  AND o.channel_id = co.id AND o.msg_id = d.msg_id - 1 AND d.msg_id % 20 = 0;

INSERT INTO read_state (reader_id, channel_id, read_until_id)
SELECT 1, c.id, max(p.msg_id) - {UNREAD_PER_CHANNEL}
FROM channels c JOIN posts p ON p.channel_id = c.id
WHERE c.username LIKE 'plan_%' AND c.status IN ('active', 'error')
GROUP BY c.id;

ANALYZE channels;
ANALYZE channel_groups;
ANALYZE read_state;
ANALYZE posts;
"""


async def ids(conn, query: str) -> list[int]:
    return [r[0] for r in await (await conn.execute(query)).fetchall()]


async def plan(conn, query: str, params=None) -> str:
    cur = await conn.execute("EXPLAIN " + query, params)
    return "\n".join(r[0] for r in await cur.fetchall())


async def test_heavy_queries_skip_seq_scan_on_posts(db):
    await db.execute(FILL)
    sample = await ids(db, "SELECT id FROM posts WHERE dup_of IS NULL ORDER BY id DESC LIMIT 30")
    dups = await ids(db, "SELECT id FROM posts WHERE dup_of IS NOT NULL ORDER BY id DESC LIMIT 5")
    origins = await ids(db, f"SELECT dup_of FROM posts WHERE id = ANY(ARRAY{dups}::bigint[])")
    cur = await db.execute(
        "SELECT channel_id, grouped_id, max(msg_id) FROM posts WHERE grouped_id IS NOT NULL"
        " GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 30"
    )
    albums = [list(col) for col in zip(*await cur.fetchall(), strict=True)]
    search = {
        "now": NOW,
        "neg": "",
        "fresh": FRESH_DAYS,
        "below": FUZZY_BELOW,
        "only": None,
        "since": None,
        "until": None,
        "limit": 20,
        "offset": 0,
        "headline": HEADLINE,
    }
    marks = {"reader": READER, "ids": [], "marks": [], "only": None, "grouped": None}
    group = await ids(db, "SELECT channel_id FROM channel_groups WHERE grp = 'Экономика'")
    plans = {
        "status.UNREAD": await plan(
            db, UNREAD, {"reader": READER, "only": None} | DEFAULTS["mode_chars"]
        ),
        "status.GAPS": await plan(db, GAPS, (NOW - timedelta(days=DEFAULTS["gap_days"]),)),
        "fetch_new.FRESH": await plan(db, FRESH, marks),
        "fetch_new.FRESH group": await plan(db, FRESH, marks | {"only": group}),
        "fetch_new.LINKS": await plan(
            db, LINKS, {"reader": READER, "ids": sample, "origins": origins}
        ),
        "fetch_new.CAPTION": await plan(
            db, CAPTION, {"chans": albums[0], "groups": albums[1], "firsts": albums[2]}
        ),
        "posts.ALSO": await plan(db, ALSO, (sample,)),
        # A rare word (0.2 % of posts) both ways: for a word in ~10 % of posts the fuzzy branch
        # (run only when exact hits are fewer than FUZZY_BELOW) rightly reads all of `posts`.
        "search.SEARCH exact": await plan(
            db, SEARCH, search | {"query": "Мелитополь", "words": "Мелитополь"}
        ),
        "search.SEARCH fuzzy": await plan(
            db, SEARCH, search | {"query": "Мелитопль", "words": "Мелитопль"}
        ),
        "dedup.MERGE": await plan(db, MERGE, {"orig": sample[0], "group": sample[1:4]}),
        "mark_read.ADVANCE before": await plan(
            db, ADVANCE, marks | {"before": NOW - timedelta(hours=10)}
        ),
        "channels.LIST": await plan(db, LIST, {"only": None}),
    }
    await db.execute(THRESHOLD, (str(DEFAULTS["dup_similarity"]),))
    plans["dedup.MATCHES"] = await plan(
        db, MATCHES, {"id": sample[0], "days": DEFAULTS["dup_window_days"], "min": MIN_CHARS}
    )
    full = {name: text for name, text in plans.items() if "Seq Scan on posts" in text}
    assert not full, "\n\n".join(f"{name}:\n{text}" for name, text in full.items())


# 60 000 calls over 30 days, one every ~43 s, of three callers (OAuth `1`, `legacy`, none).
CALLS = """
INSERT INTO tool_calls (at, tool, args, ok, subject)
SELECT now() - make_interval(secs => i * 43),
       (ARRAY['status', 'remember', 'channels', 'mark_read'])[1 + i % 4],
       '{"action": "add", "targets": ["a", "b"]}', i % 10 <> 0,
       (ARRAY['1', 'legacy', NULL])[1 + i % 3]
FROM generate_series(0, 59999) i;
ANALYZE tool_calls;
"""


async def test_write_limit_count_uses_subject_index(db):
    """`calllog.USED` (every write call over HTTP) reads the last hour of one subject through
    `tool_calls_subject_at_idx`, not the whole log."""
    await db.execute(CALLS)
    text = await plan(db, USED, {"subject": "1", "tool": "channels"})
    assert "tool_calls_subject_at_idx" in text and "Seq Scan" not in text, text
