"""`status`: the first call of every reading (concept «MCP server» → «`status`»).

    now 2026-11-25 09:12 · last pass 09:00 (ok, 41 new) · flood: none · backup pulled 5 days ago
    joins: 3 queued · 2 to identify · 4/15 in 24 h · join flood: none
    unread 212 posts in 27 channels (ads hidden: 9) · full ≈ 184k chars · brief ≈ 61k · …
      Экономика 64: econ_x 12, rates_y 9
    plan full: 3 parts of ≤ 90k chars
      part 1/3 ≈ 88k · Экономика: #1, #3, #7
      …
    errors: closed_chan (invite expired) · collector idle > 60 min: no
    gaps 7d: 3 missing ids · econ_x 2 · rates_y 1
    forecasts overdue 2: econ_x#14 (12-20) · macro_z#3 (11-30)
    memory: 3 topics need compaction · econ_x dossier 91 800/100 000

Unread = posts of reader 1 with `msg_id > read_until_id`, not deleted, not ads, not duplicates,
of `active` and `error` channels (`READABLE`: not while `new`/`joining` load history, not
`paused`/`archived`); an album (`grouped_id`) counts as one post. Empty
tables give the same lines with zeros. The volume estimate per mode (`unread_channels`) is what
the `fetch_new` pages of that mode would hold, in thousands of chars rounded up. The plan of
parts of `mode` (`app/mcp/parts.py`) is shown only when the unread needs more than one part.
`gaps` = missing message ids among the stored posts of the last `gap_days` days per channel
(ads and deleted posts are stored; skipped service messages count): information, not an error.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from math import ceil
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

from app.common.dates import local_tz, show, show_short
from app.common.state import get_page_chars, get_state
from app.mcp.errors import ToolError, tool_errors
from app.mcp.formatters import QUOTE, SEP, cut, post_text, spaced
from app.mcp.parts import plan_lines

READER = 1
# Concept «Backup»: weekly pulls; status reminds when the last one is older than this.
BACKUP_REMIND_DAYS = 7

NAME = "COALESCE(c.username, c.title, '#' || c.id)"
# Channels whose posts can be unread (N8): `new`/`joining` load history with no read mark yet
# (`READ_ALL` comes with `active`), `paused`/`archived` are left out of the digest (A11).
READABLE = "c.status IN ('active', 'error')"
POST_KEY = "COALESCE('g' || p.grouped_id, 'm' || p.msg_id)"  # an album counts once
# A duplicate `p` is hidden while its original is unread (read_state only) and shown; after
# that it is a post of its own (`fetch_new`: `repost of <original> (already read)`). An original
# of a channel that is not `READABLE` never gets read, so its duplicates are shown at once (N12);
# the alias `c` inside the subquery shadows the outer `c` on purpose. A scalar subquery (at most
# one row: keys `o.id`, `c.id`, `ro`), not `EXISTS`: the planner may turn a correlated `EXISTS`
# into one hashed subplan built by reading all of `posts`; a scalar one always looks the
# original up by `posts_pkey` (`tests/test_query_plans.py`). Parameter `only` = the channel ids
# of the reading (NULL = all): an original outside them is not read in it, so its duplicate is
# shown as `repost of <original>` (A12); `status` and `channels list` pass NULL.
DUP_HIDDEN = f"""(p.dup_of IS NOT NULL AND COALESCE((
  SELECT o.msg_id > COALESCE(ro.read_until_id, 0) FROM posts o
  JOIN channels c ON c.id = o.channel_id AND {READABLE}
  LEFT JOIN read_state ro ON ro.channel_id = o.channel_id AND ro.reader_id = {READER}
  WHERE o.id = p.dup_of AND o.deleted_at IS NULL AND NOT o.is_ad
    AND (%(only)s::bigint[] IS NULL OR o.channel_id = ANY(%(only)s::bigint[]))), false))"""
# Channels waiting for the collector (`channels list`, `status`): not a member, no pending join
# request. Identified ones (`tg_id`) are the join queue, place by id; the others are first
# looked up within `resolve_per_pass` (N33). `REQUESTED` = `app/collector/joins.py`
# `REQUESTED` (no Telethon here).
REQUESTED = "заявка подана, ждём одобрения"
_WAITING = f"""c.status IN ('new', 'joining') AND NOT c.member
  AND c.error IS DISTINCT FROM '{REQUESTED}'"""
QUEUED = f"({_WAITING} AND c.tg_id IS NOT NULL)"
TO_IDENTIFY = f"({_WAITING} AND c.tg_id IS NULL)"
QUEUE_SIZE = f"""SELECT count(*) FILTER (WHERE {QUEUED}), count(*) FILTER (WHERE {TO_IDENTIFY})
FROM channels c"""
# The collector's join limit: real joins (`joined_at`) in the rolling 24 h.
JOINED_24H = "SELECT count(*) FROM channels WHERE joined_at > now() - interval '24 hours'"

# The volume estimate of `fetch_new` pages: a unit's text (an album's parts together) cut to
# `mode_chars[mode]`, plus `POST_LINE_CHARS` per unit (head line `[ref] date · views · media`,
# newlines, `[cut, N]`, `also:`, the `QUOTE` of a text line: a few more lines of a long text
# add 2 chars each, noise) and, per channel with unread posts, `CHANNEL_LINE_CHARS`
# (`== name · groups · side · card vN`, the forecasts line) and its card head. Layout constants,
# not settings: fitted by `tests/test_status.py` `test_volume_matches_fetch_new`.
MODES = ("full", "brief", "headlines")
POST_LINE_CHARS = 50 + len(QUOTE)
CHANNEL_LINE_CHARS = 60

# Unread units per channel (`posts`: shown, `ads`: hidden ads) with their text length summed
# per mode; `fetch_new` shows the same units. Starts from the `READABLE` channels and reads each
# one's posts above its mark through `LATERAL`, so `UNIQUE (channel_id, msg_id)` bounds the scan
# to the unread range (N27), not the whole archive.
UNREAD = f"""
SELECT c.id, {NAME}, u.posts, u.ads,
       ARRAY(SELECT grp FROM channel_groups g WHERE g.channel_id = c.id ORDER BY grp),
       u.full_text, u.brief_text, u.headlines_text, COALESCE(length(k.head), 0)
FROM channels c
LEFT JOIN read_state r ON r.channel_id = c.id AND r.reader_id = %(reader)s
CROSS JOIN LATERAL (
  SELECT count(*) FILTER (WHERE shown) AS posts, count(*) FILTER (WHERE ad) AS ads,
         COALESCE(sum(least(chars, %(full)s)) FILTER (WHERE shown), 0) AS full_text,
         COALESCE(sum(least(chars, %(brief)s)) FILTER (WHERE shown), 0) AS brief_text,
         COALESCE(sum(least(chars, %(headlines)s)) FILTER (WHERE shown), 0) AS headlines_text
  FROM (
    SELECT bool_or(NOT p.is_ad AND NOT {DUP_HIDDEN}) AS shown,
           bool_or(p.is_ad) AS ad, sum(length(btrim(p.text))) AS chars
    FROM posts p
    WHERE p.channel_id = c.id AND p.msg_id > COALESCE(r.read_until_id, 0)
      AND p.deleted_at IS NULL
    GROUP BY {POST_KEY}
  ) units
) u
LEFT JOIN cards k ON k.channel_id = c.id
WHERE {READABLE} AND (u.posts > 0 OR u.ads > 0)
ORDER BY u.posts DESC, 2
"""

ERRORS = f"""
SELECT {NAME}, c.error FROM channels c
WHERE c.error IS NOT NULL AND c.status <> 'archived' ORDER BY c.id
"""

# Missing message ids per channel among its stored posts dated from `since` (ads and deleted
# posts are stored, so they are no gap; service messages the collector skips are). A `LATERAL`
# per channel reads only its window through `posts_ch_date_idx`.
GAPS = f"""
SELECT {NAME}, g.missing FROM channels c
CROSS JOIN LATERAL (
  SELECT max(p.msg_id) - min(p.msg_id) + 1 - count(*) AS missing
  FROM posts p WHERE p.channel_id = c.id AND p.date >= %s
) g
WHERE g.missing > 0
ORDER BY g.missing DESC, 1
"""
GAPS_SHOWN = 3  # channels named in the `gaps` line, the rest as `+N channels`

OVERDUE = f"""
SELECT {NAME}, f.id, f.deadline FROM forecasts f JOIN channels c ON c.id = f.channel_id
WHERE f.status = 'open' AND f.deadline < %s ORDER BY f.deadline, f.id
"""

# Live size of each dossier topic = what memory_read shows: the last not revoked summary,
# entries dated after its covers_until, and shifts always (all entries if no summary).
TOPIC_SIZES = f"""
WITH last_summary AS (
  SELECT DISTINCT ON (COALESCE(channel_id, 0), topic_id)
         COALESCE(channel_id, 0) AS ch, topic_id, id, covers_until
  FROM dossier WHERE kind = 'summary' AND revoked_at IS NULL
  ORDER BY COALESCE(channel_id, 0), topic_id, id DESC
)
SELECT CASE WHEN d.channel_id IS NULL THEN '_global' ELSE {NAME} END, sum(length(d.text))
FROM dossier d
LEFT JOIN last_summary s ON s.ch = COALESCE(d.channel_id, 0) AND s.topic_id = d.topic_id
LEFT JOIN channels c ON c.id = d.channel_id
WHERE d.revoked_at IS NULL
  AND CASE WHEN d.kind = 'summary' THEN d.id = s.id
           ELSE s.id IS NULL OR d.kind = 'shift' OR d.date > s.covers_until END
GROUP BY 1, d.topic_id
"""


@dataclass
class Unread:
    """A channel with unread posts or hidden ads; `chars` = estimated `fetch_new` chars per mode."""

    id: int
    name: str
    groups: list[str]  # sorted; empty = no group
    posts: int
    ads: int
    chars: dict[str, int]


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _at(value: str | None) -> datetime | None:
    """A stored ISO 8601 UTC string of `state` as a datetime."""
    return datetime.fromisoformat(value) if value else None


def _clock(dt: datetime, now: datetime, tz: ZoneInfo) -> str:
    """`09:00` on the local day of `now`, else `11-24 21:00`."""
    if dt.astimezone(tz).date() == now.astimezone(tz).date():
        return f"{dt.astimezone(tz):%H:%M}"
    return show_short(dt, tz)


async def _head(conn: AsyncConnection, now: datetime, tz: ZoneInfo) -> str:
    parts = [f"now {show(now, tz)}"]
    last = await get_state(conn, "last_pass")
    if last is None:
        parts.append("last pass: never")
    else:
        n = len(last["errors"])
        result = "ok" if n == 0 else f"{n} error{'s' if n > 1 else ''}"
        result = f"{result}, {last['new_posts']} new"
        if last.get("net"):  # connect or probe hit the network, the session may be fine (N20)
            result = f"FAILED: Telegram unreachable: {last['fatal']}"
        elif last.get("fatal"):  # the session probe failed, nothing was collected (N9)
            result = f"FAILED: {last['fatal']}; check the session: ops/login.sh"
        parts.append(f"last pass {_clock(_at(last['at']), now, tz)} ({result})")
    flood = _at(await get_state(conn, "flood_until"))
    parts.append(
        f"flood: until {_clock(flood, now, tz)}" if flood and flood > now else "flood: none"
    )
    pulled = _at(await get_state(conn, "backup_pulled_at"))
    if pulled is None:
        parts.append("backup pulled: never, pull a dump (ops/pull-backup.sh)")
    else:
        days = (now - pulled).days
        backup = f"backup pulled {days} day{'' if days == 1 else 's'} ago"
        if days > BACKUP_REMIND_DAYS:
            backup += ", pull a fresh dump (ops/pull-backup.sh)"
        parts.append(backup)
    return SEP.join(parts)


async def _joins(conn: AsyncConnection, now: datetime, tz: ZoneInfo) -> str:
    queued, unknown = await (await conn.execute(QUEUE_SIZE)).fetchone()
    joined = (await (await conn.execute(JOINED_24H)).fetchone())[0]
    per_day = await get_state(conn, "join_per_day")
    flood = _at(await get_state(conn, "join_flood_until"))
    wait = f"until {_clock(flood, now, tz)}" if flood and flood > now else "none"
    return SEP.join(
        [
            f"joins: {queued} queued",
            f"{unknown} to identify",
            f"{joined}/{per_day} in 24 h",
            f"join flood: {wait}",
        ]
    )


async def unread_channels(conn: AsyncConnection) -> list[Unread]:
    """Channels with unread posts or hidden ads, by posts desc, then name."""
    limits = await get_state(conn, "mode_chars")
    cur = await conn.execute(
        UNREAD, {"reader": READER, "only": None} | {m: limits[m] for m in MODES}
    )
    out = []
    for cid, name, posts, ads, groups, *texts, head in await cur.fetchall():
        frame = posts * POST_LINE_CHARS + CHANNEL_LINE_CHARS + head if posts else 0
        chars = {m: int(text) + frame for m, text in zip(MODES, texts, strict=True)}
        out.append(Unread(cid, name, groups, posts, ads, chars))
    return out


def _unread(rows: list[Unread]) -> list[str]:
    total = sum(r.posts for r in rows)
    ads = sum(r.ads for r in rows)
    with_posts = [r for r in rows if r.posts]
    volume = [f"{m} ≈ {ceil(sum(r.chars[m] for r in rows) / 1000)}k" for m in MODES]
    volume[0] += " chars"
    lines = [
        SEP.join(
            [f"unread {total} posts in {len(with_posts)} channels (ads hidden: {ads})", *volume]
        )
    ]
    groups: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for r in with_posts:  # already sorted by posts desc, name
        for grp in r.groups or ["no group"]:
            groups[grp].append((r.name, r.posts))
    ranked = sorted(groups.items(), key=lambda g: (-sum(n for _, n in g[1]), g[0]))
    for grp, chans in ranked:
        listed = ", ".join(f"{name} {n}" for name, n in chans)
        lines.append(f"  {grp} {sum(n for _, n in chans)}: {listed}")
    return lines


async def _errors(conn: AsyncConnection, now: datetime) -> str:
    cur = await conn.execute(ERRORS)
    errors = ", ".join(f"{name} ({error})" for name, error in await cur.fetchall()) or "none"
    last = await get_state(conn, "last_pass")
    if last is None:  # before the first pass the collector is not idle, just new (N33)
        return f"errors: {errors}{SEP}collector: no pass yet"
    stale = await get_state(conn, "pass_stale_min")
    idle = (now - _at(last["at"])).total_seconds() >= stale * 60
    return f"errors: {errors}{SEP}collector idle > {stale} min: {'yes' if idle else 'no'}"


async def _gaps(conn: AsyncConnection, now: datetime) -> str:
    days = await get_state(conn, "gap_days")
    rows = await (await conn.execute(GAPS, (now - timedelta(days=days),))).fetchall()
    if not rows:
        return f"gaps {days}d: none"
    total = sum(n for _, n in rows)
    parts = [f"gaps {days}d: {total} missing id{'' if total == 1 else 's'}"]
    parts += [f"{name} {n}" for name, n in rows[:GAPS_SHOWN]]
    more = len(rows) - GAPS_SHOWN
    if more > 0:
        parts.append(f"+{more} channel{'' if more == 1 else 's'}")
    return SEP.join(parts)


async def _forecasts(conn: AsyncConnection, today: date) -> str:
    cur = await conn.execute(OVERDUE, (today,))
    rows = await cur.fetchall()
    line = f"forecasts overdue {len(rows)}"
    if rows:
        line += ": " + SEP.join(f"{name}#{fid} ({deadline:%m-%d})" for name, fid, deadline in rows)
    return line


async def _memory(conn: AsyncConnection) -> str:
    soft = await get_state(conn, "topic_soft")
    limit = await get_state(conn, "dossier_channel_max")
    cur = await conn.execute(TOPIC_SIZES)
    sizes = await cur.fetchall()
    per_channel: dict[str, int] = defaultdict(int)
    for name, chars in sizes:
        per_channel[name] += chars
    need = sum(1 for _, chars in sizes if chars > soft)
    largest = min(per_channel.items(), key=lambda c: (-c[1], c[0]), default=None)
    dossier = f"{largest[0]} dossier {spaced(largest[1])}" if largest else "dossier 0"
    return f"memory: {need} topics need compaction{SEP}{dossier}/{spaced(limit)}"


async def render(
    conn: AsyncConnection, now: datetime, mode: str = "full", max_parts: int | None = None
) -> str:
    """The status text at the UTC moment `now` with the plan of `mode` in at most `max_parts`
    parts (None → `state.parts_max`), cut to `state.page_chars`."""
    post_text("", mode, await get_state(conn, "mode_chars"))  # an unknown mode fails first
    if max_parts is not None and max_parts < 1:
        raise ToolError("bad_args", f"max_parts={max_parts} is below 1", "Pass 1 or more")
    if max_parts is None:
        max_parts = await get_state(conn, "parts_max")
    tz = await local_tz(conn)
    rows = await unread_channels(conn)
    lines = [
        await _head(conn, now, tz),
        await _joins(conn, now, tz),
        *_unread(rows),
        *plan_lines(rows, mode, await get_state(conn, "part_chars"), max_parts),
        await _errors(conn, now),
        await _gaps(conn, now),
        await _forecasts(conn, now.astimezone(tz).date()),
        await _memory(conn),
    ]
    out = "\n".join(lines)
    limit = await get_page_chars(conn)
    return out if len(out) <= limit else cut(out, limit - len(f" [cut, {len(out)}]"))


@tool_errors
async def status(conn: AsyncConnection, mode: str = "full", max_parts: int | None = None) -> str:
    """Start every reading here: collector health, joins, unread by group with its size per mode,
    the plan of parts of mode within max_parts, errors, id gaps, overdue forecasts, memory."""
    return await render(conn, _utcnow(), mode, max_parts)
