"""`fetch_new`: unread posts, one page per call (concept «MCP-сервер» → «`fetch_new`»).

    page 1 · 58 posts · 39 120 chars · left 154 · cursor=eyIxIjo0NTE1LCJwIjoxfQ
    == econ_x · Экономика · side ru_independent · card v7
       Card head, each line indented by 3 spaces.
       Open forecasts: 1 (12-20) · hit 3 of 7
    [econ_x/4512] 11-24 14:05 · views 12k x1.8 · album 3 photo
    > Post text cut to mode_chars[mode] at a sentence end… [cut, 2340]
      also: rates_y/881, macro_z/90
    [econ_x/4515] 11-24 18:40 · views 7k @3h · repost of china_w/7701 (already read)

Unread (reader 1) = `msg_id > max(read_until_id, cursor[channel])` of an `active` or `error`
channel (`READABLE`), not deleted, not an ad, not a hidden duplicate (`DUP_HIDDEN`: its original
is unread in a channel of this reading, A12; outside it the duplicate is `repost of`); an album
(`grouped_id`) is one post (the count of `status`). Channels with more unread first (then by
name), a channel's posts in msg_id (= time) order. Posts are taken in rounds (N28): each round
gives every channel, in channel order, up to `state.page_per_channel` more posts, until the
first post that does not fit `state.page_chars`; on the page each channel's posts stand
together under one channel line. `left` = unread posts after this page. The cursor
out = the cursor in + each channel's last msg_id given + the page number + kind `new` and the
filter of the reading (`_reading`); a channel with nothing left gets its newest msg_id, so hidden
ads and duplicates are covered.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from psycopg import AsyncConnection

from app.common.cursor import encode_cursor, read_cursor
from app.common.dates import local_tz
from app.common.refs import ref_of, resolve_channel
from app.common.state import get_page_chars, get_state
from app.mcp.errors import ToolError, tool_errors
from app.mcp.formatters import SEP, Page, media_of, post_block, post_head, post_text
from app.mcp.memory_common import forecast_heads
from app.mcp.tools.status import DUP_HIDDEN, NAME, POST_KEY, READABLE, READER

# Resonance = views / median views of the channel's posts dated in [now - MEDIAN_SPAN,
# now - FRESH_AGE), shown only for views measured FRESH_AGE or more after the post (a young
# post still gains views); views measured earlier show the post's age then: `@3h` (N31).
MEDIAN_SPAN = timedelta(days=30)
FRESH_AGE = timedelta(days=1)
HEAD_INDENT = "   "

# One statement, so counts, posts and newest msg_ids come from one snapshot: a post the
# collector adds meanwhile is either shown and counted or left above the cursor.
# A row per shown unread post, plus each channel's newest post (any kind) carrying `top`;
# `n` = unit number in the channel, `total` = units. No quota cut: rounds fill the page (N28).
# `fresh` reads each channel's posts above its mark through `UNIQUE (channel_id, msg_id)`:
# `OFFSET 0` keeps the `LATERAL` from being flattened into a join, for which the planner, not
# knowing the marks, guesses a third of the archive unread and reads all of `posts`.
FRESH = f"""
WITH marks AS (
  SELECT c.id AS channel_id, GREATEST(COALESCE(r.read_until_id, 0), COALESCE(k.mark, 0)) AS mark
  FROM channels c
  LEFT JOIN read_state r ON r.channel_id = c.id AND r.reader_id = %(reader)s
  LEFT JOIN unnest(%(ids)s::bigint[], %(marks)s::bigint[]) AS k(channel_id, mark)
         ON k.channel_id = c.id
  WHERE {READABLE}
    AND (%(only)s::bigint[] IS NULL OR c.id = ANY(%(only)s::bigint[]))
),
fresh AS (
  SELECT p.* FROM marks m CROSS JOIN LATERAL (
    SELECT p.id, p.dup_of, p.channel_id, p.msg_id, p.date, p.text, p.media_kind, p.views,
           p.views_updated_at, p.grouped_id,
           {POST_KEY} AS key, p.deleted_at IS NULL AND NOT p.is_ad AND NOT {DUP_HIDDEN} AS shown
    FROM posts p WHERE p.channel_id = m.channel_id AND p.msg_id > m.mark
    OFFSET 0
  ) p
),
units AS (
  SELECT channel_id, key,
         row_number() OVER (PARTITION BY channel_id ORDER BY min(msg_id)) AS n,
         count(*) OVER (PARTITION BY channel_id) AS total
  FROM fresh WHERE shown GROUP BY channel_id, key
),
ranked AS (
  SELECT f.*, u.n, max(u.total) OVER w AS total, max(f.msg_id) OVER w AS top
  FROM fresh f LEFT JOIN units u ON u.channel_id = f.channel_id AND u.key = f.key AND f.shown
  WINDOW w AS (PARTITION BY f.channel_id)
)
SELECT r.channel_id, {NAME}, c.username, c.tg_id, COALESCE(r.total, 0), r.top,
       r.n, r.id, r.dup_of, r.msg_id, r.date, r.text, r.media_kind, r.views, r.views_updated_at,
       r.grouped_id
FROM ranked r JOIN channels c ON c.id = r.channel_id
WHERE r.n IS NOT NULL OR r.msg_id = r.top
ORDER BY r.channel_id, r.n NULLS LAST, r.msg_id
"""

# The channel line, the card head and the median views for resonance.
INFO = """
SELECT c.id, c.side, k.version, k.head,
       ARRAY(SELECT grp FROM channel_groups g WHERE g.channel_id = c.id ORDER BY grp),
       (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY p.views) FROM posts p
        WHERE p.channel_id = c.id AND p.views IS NOT NULL AND NOT p.is_ad
          AND p.deleted_at IS NULL AND p.date >= %(since)s AND p.date < %(until)s)
FROM channels c LEFT JOIN cards k ON k.channel_id = c.id
WHERE c.id = ANY(%(ids)s::bigint[])
"""

# Duplicates of the selected posts (`also:`) and the originals of the shown duplicates.
LINKS = """
SELECT q.id, q.dup_of, c.username, c.tg_id, q.msg_id, q.text,
       q.msg_id <= COALESCE(r.read_until_id, 0)
FROM posts q JOIN channels c ON c.id = q.channel_id
LEFT JOIN read_state r ON r.channel_id = q.channel_id AND r.reader_id = %(reader)s
WHERE (q.dup_of = ANY(%(ids)s::bigint[]) AND q.deleted_at IS NULL)
   OR q.id = ANY(%(origins)s::bigint[])
ORDER BY q.date, q.id
"""

# Parts below the first shown part of the shown albums (N32): an album whose first part was read
# before the rest came. By `posts_grouped_idx`.
CAPTION = """
SELECT p.channel_id, p.id, p.dup_of, p.msg_id, p.date, p.text, p.media_kind, p.views,
       p.views_updated_at, p.grouped_id
FROM unnest(%(chans)s::bigint[], %(groups)s::bigint[], %(firsts)s::bigint[])
     AS a(channel_id, grouped_id, first)
JOIN posts p ON p.channel_id = a.channel_id AND p.grouped_id = a.grouped_id
            AND p.msg_id < a.first
WHERE p.deleted_at IS NULL AND NOT p.is_ad
ORDER BY p.msg_id
"""


@dataclass
class _Post:
    id: int
    dup_of: int | None
    msg_id: int
    date: datetime
    text: str
    media: str | None
    views: int | None
    views_at: datetime | None  # `views_updated_at`: when `views` were measured
    grouped_id: int | None = None
    also: list[str] = field(default_factory=list)  # refs of its duplicates
    note: str = ""  # `repost of <ref>` (+ ` (already read)`) for a shown duplicate
    read: bool = False  # a read part heading an album continued above the mark (N32)


@dataclass
class _Channel:
    name: str
    username: str | None
    tg_id: int | None
    total: int  # unread posts (units) above the mark
    top: int  # newest msg_id above the mark, hidden posts included
    units: list[list[_Post]] = field(default_factory=list)  # unread units, msg_id order
    line: str = ""  # channel line + card head
    median: float | None = None


async def _selected(
    conn: AsyncConnection, group: str | None, channels: list[str] | None
) -> list[int] | None:
    """Channel ids allowed by `channels` and `group` (both given: both apply); None = all."""
    only: list[int] | None = None
    if channels:
        only = []
        for name in channels:
            channel_id = await resolve_channel(conn, name)
            if channel_id is None:
                raise ToolError("bad_args", "_global has no posts", "Pass channel names")
            only.append(channel_id)
    if group is not None:
        cur = await conn.execute(
            "SELECT channel_id FROM channel_groups WHERE lower(grp) = lower(%s)", (group.strip(),)
        )
        in_group = [row[0] for row in await cur.fetchall()]
        if not in_group:
            raise ToolError(
                "bad_args", "no channel is in this group", "Pass a group shown by status()"
            )
        only = in_group if only is None else [c for c in only if c in in_group]
    return only


async def _reading(
    conn: AsyncConnection, group: str | None, channels: list[str] | None, cursor: str | None
) -> tuple[dict[int, int], int, str | None, list[int] | None]:
    """Marks, last page and the filter of the reading (N29): a group, or the ascending ids
    `_selected` allows when `channels` are given. A call without both takes the cursor's filter
    (a cursor issued before P5 has none: all channels); a call with them must match a P5
    cursor's, else `bad_cursor`."""
    marks, page, kind, cur_group, cur_ids = read_cursor(cursor, "new")
    if group is None and not channels:
        return marks, page, cur_group, cur_ids
    ids = sorted(set(await _selected(conn, group, channels))) if channels else None
    group = None if channels else group.strip()
    if kind is not None and (
        ids != (sorted(cur_ids) if cur_ids is not None else None)
        or (group or "").lower() != (cur_group or "").lower()
    ):
        raise ToolError(
            "bad_cursor",
            "the cursor is of a reading with another group or channels",
            "Repeat the call with the group and channels of its first page, or without them",
        )
    return marks, page, group, ids


async def _channels(
    conn: AsyncConnection, marks: dict[int, int], only: list[int] | None
) -> dict[int, _Channel]:
    cur = await conn.execute(
        FRESH,
        {"reader": READER, "ids": list(marks), "marks": list(marks.values()), "only": only},
    )
    chans: dict[int, _Channel] = {}
    for row in await cur.fetchall():
        cid, name, username, tg_id, total, top, n = row[:7]
        ch = chans.setdefault(cid, _Channel(name, username, tg_id, total, top))
        if n is None:  # only the `top` carrier
            continue
        if len(ch.units) < n:  # n counts 1, 2, ... within a channel
            ch.units.append([])
        ch.units[-1].append(_Post(*row[7:]))
    return chans


async def _info(conn: AsyncConnection, chans: dict[int, _Channel], now: datetime) -> None:
    """Channel line (`== name · groups · side x · card vN` + card head + the forecasts line of
    a channel with forecasts, card or not) and median views."""
    args = {"ids": list(chans), "since": now - MEDIAN_SPAN, "until": now - FRESH_AGE}
    cur = await conn.execute(INFO, args)
    rows = await cur.fetchall()
    forecasts = await forecast_heads(conn, list(chans))
    for cid, side, version, head, groups, median in rows:
        ch = chans[cid]
        parts = [f"== {ch.name}"]
        parts += [", ".join(groups)] if groups else []
        parts += [f"side {side}"] if side else []
        parts += [f"card v{version}"] if version else []
        heads = [s.strip() for s in (head or "").splitlines() if s.strip()]
        heads += [forecasts[cid]] if cid in forecasts else []
        ch.line = "\n".join([SEP.join(parts), *(HEAD_INDENT + s for s in heads)])
        ch.median = median


async def _links(conn: AsyncConnection, chans: dict[int, _Channel]) -> None:
    """`also` refs of the selected posts and the `note` of the shown duplicates."""
    posts = [p for ch in chans.values() for unit in ch.units for p in unit]
    args = {
        "reader": READER,
        "ids": [p.id for p in posts],
        "origins": [p.dup_of for p in posts if p.dup_of],
    }
    cur = await conn.execute(LINKS, args)
    also: dict[int, list[str]] = defaultdict(list)
    origins: dict[int, tuple[str, str]] = {}
    for pid, dup_of, username, tg_id, msg_id, text, read in await cur.fetchall():
        ref = ref_of(username, tg_id, msg_id)
        if dup_of is None:  # an original (dup_of always points at a post without dup_of)
            origins[pid] = (f"repost of {ref}" + (" (already read)" if read else ""), text)
        else:
            also[dup_of].append(ref)
    for p in posts:
        p.also = also[p.id]
        if p.dup_of in origins:
            p.note, text = origins[p.dup_of]
            if p.text.strip() == text.strip():  # a plain forward: the channel added no text
                p.text = ""


async def _captions(conn: AsyncConnection, chans: dict[int, _Channel]) -> None:
    """Put the read parts of an album continued above the mark before its new parts (N32).
    After `_links`: the read parts get no `also` or `note`."""
    heads = [(cid, u[0].grouped_id, u[0].msg_id) for cid, ch in chans.items() for u in ch.units]
    heads = [h for h in heads if h[1] is not None]
    if not heads:
        return
    chan_ids, groups, firsts = (list(col) for col in zip(*heads, strict=True))
    args = {"chans": chan_ids, "groups": groups, "firsts": firsts}
    read: dict[tuple[int, int], list[_Post]] = defaultdict(list)
    for cid, *row in await (await conn.execute(CAPTION, args)).fetchall():
        read[cid, row[-1]].append(_Post(*row, read=True))
    for cid, ch in chans.items():
        for unit in ch.units:
            unit[:0] = read.get((cid, unit[0].grouped_id), [])


def _block(ch: _Channel, unit: list[_Post], mode: str, mode_chars: dict, tz) -> str:
    """An album shows as its first post with the media and texts of all its parts; an album
    continued above the mark (`_captions`) as `album continued · <new parts>`."""
    first = unit[0]
    if first.read:
        new = [p.media for p in unit if not p.read]
        kinds = "/".join(dict.fromkeys(k for k in new if k))
        media = f"album continued · {len(new)}" + (f" {kinds}" if kinds else "")
    else:
        media = media_of([p.media for p in unit])
    ratio = measured_h = None
    if first.views is not None and first.views_at is not None:
        age = first.views_at - first.date
        if age >= FRESH_AGE:
            ratio = first.views / ch.median if ch.median else None
        else:
            measured_h = max(0, int(age.total_seconds() // 3600))
    head = post_head(
        ref_of(ch.username, ch.tg_id, first.msg_id),
        first.date,
        tz,
        views=first.views,
        ratio=ratio,
        measured_h=measured_h,
        media=media,
        notes=[p.note for p in unit if p.note],
    )
    text = "\n".join(p.text.strip() for p in unit if p.text.strip())
    also = [ref for p in unit for ref in p.also]
    return post_block(head, post_text(text, mode, mode_chars) if text else "", also)


async def render(
    conn: AsyncConnection,
    now: datetime,
    group: str | None = None,
    channels: list[str] | None = None,
    mode: str = "full",
    cursor: str | None = None,
) -> str:
    """The page at the UTC moment `now` (the median of resonance depends on it)."""
    mode_chars = await get_state(conn, "mode_chars")
    post_text("", mode, mode_chars)  # an unknown mode fails before any work
    marks, last_page, group, ids = await _reading(conn, group, channels, cursor)
    number = last_page + 1
    only = ids if ids is not None else await _selected(conn, group, None)
    chans = await _channels(conn, marks, only)
    await _info(conn, chans, now)
    await _links(conn, chans)
    await _captions(conn, chans)
    tz = await local_tz(conn)

    keep = {"kind": "new", "group": group, "channels": ids}  # the filter goes on in the cursor
    bound = encode_cursor(marks | {cid: ch.top for cid, ch in chans.items()}, number, **keep)
    page_chars = await get_page_chars(conn)
    order = sorted(chans.items(), key=lambda c: (-c[1].total, c[1].name))
    # Pick in round order on a trial page; the page lays the same blocks out by channel (the
    # same blocks, so the same length: all fit).
    trial = Page(page_chars, bound)
    picked: dict[int, list[str]] = defaultdict(list)
    for cid, i in _rounds(order, await get_state(conn, "page_per_channel")):
        ch = chans[cid]
        block = _block(ch, ch.units[i], mode, mode_chars, tz)
        if not trial.add(block if i else f"{ch.line}\n{block}"):
            break
        picked[cid].append(trial.blocks[-1])
    page = Page(page_chars, bound)
    out = dict(marks)
    for cid, ch in order:
        for block in picked[cid]:
            page.add(block)
        if picked[cid]:
            out[cid] = ch.units[len(picked[cid]) - 1][-1].msg_id
        if len(picked[cid]) == ch.total:  # nothing left: cover hidden ads and duplicates too
            out[cid] = ch.top
    left = sum(ch.total for ch in chans.values()) - page.posts
    return page.render(number, left, encode_cursor(out, number, **keep))


def _rounds(order: list[tuple[int, _Channel]], per_round: int):
    """(channel id, unit index) in round order: each round, every channel in `order` gives its
    next `per_round` units (N28)."""
    longest = max((len(ch.units) for _, ch in order), default=0)
    for start in range(0, longest, per_round):
        for cid, ch in order:
            for i in range(start, min(start + per_round, len(ch.units))):
                yield cid, i


@tool_errors
async def fetch_new(
    conn: AsyncConnection,
    group: str | None = None,
    channels: list[str] | None = None,
    mode: str = "full",
    cursor: str | None = None,
) -> str:
    """Unread posts, busiest channels first, one page per call; mode full, brief or headlines.
    While left > 0 call again with the page's cursor; after the digest pass it to mark_read."""
    return await render(conn, datetime.now(UTC), group, channels, mode, cursor)
