"""`status`: the first call of every reading (concept «MCP-сервер» → «`status`»).

    now 2026-11-25 09:12 · last pass 09:00 (ok, 41 new) · flood: none · backup pulled 5 days ago
    unread 212 posts in 27 channels (ads hidden: 9)
      Экономика 64: econ_x 12, rates_y 9
    errors: closed_chan (invite expired) · collector idle > 60 min: no
    forecasts overdue 2: econ_x#14 (12-20) · macro_z#3 (11-30)
    memory: 3 topics need compaction · econ_x dossier 36 800/40 000

Unread = posts of reader 1 with `msg_id > read_until_id`, not deleted, not ads, not duplicates;
an album (`grouped_id`) counts as one post. Empty tables give the same lines with zeros.
"""

from collections import defaultdict
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

from app.common.dates import local_tz, show, show_short
from app.common.state import get_state
from app.mcp.formatters import SEP, cut, spaced

READER = 1
# Concept «Риски»: weekly pulls; status reminds when the last one is older than this.
BACKUP_REMIND_DAYS = 7

NAME = "COALESCE(c.username, c.title, '#' || c.id)"
POST_KEY = "COALESCE('g' || p.grouped_id, 'm' || p.msg_id)"  # an album counts once
# A duplicate `p` is hidden while its original is unread (read_state only) and shown; after
# that it is a post of its own (`fetch_new`: `repost of <original> (already read)`).
DUP_HIDDEN = f"""(p.dup_of IS NOT NULL AND EXISTS (
  SELECT 1 FROM posts o
  LEFT JOIN read_state ro ON ro.channel_id = o.channel_id AND ro.reader_id = {READER}
  WHERE o.id = p.dup_of AND o.deleted_at IS NULL AND NOT o.is_ad
    AND o.msg_id > COALESCE(ro.read_until_id, 0)))"""

UNREAD = f"""
SELECT {NAME}, posts, ads, ARRAY(SELECT grp FROM channel_groups g WHERE g.channel_id = c.id)
FROM (
  SELECT p.channel_id,
         count(DISTINCT {POST_KEY}) FILTER (WHERE NOT p.is_ad AND NOT {DUP_HIDDEN}) AS posts,
         count(DISTINCT {POST_KEY}) FILTER (WHERE p.is_ad) AS ads
  FROM posts p
  LEFT JOIN read_state r ON r.channel_id = p.channel_id AND r.reader_id = %s
  WHERE p.msg_id > COALESCE(r.read_until_id, 0) AND p.deleted_at IS NULL
  GROUP BY p.channel_id
) u JOIN channels c ON c.id = u.channel_id
ORDER BY posts DESC, 1
"""

ERRORS = f"""
SELECT {NAME}, c.error FROM channels c
WHERE c.error IS NOT NULL AND c.status <> 'archived' ORDER BY c.id
"""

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
        parts.append(
            f"last pass {_clock(_at(last['at']), now, tz)} ({result}, {last['new_posts']} new)"
        )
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


async def _unread(conn: AsyncConnection) -> list[str]:
    cur = await conn.execute(UNREAD, (READER,))
    rows = [r for r in await cur.fetchall() if r[1] or r[2]]
    total = sum(r[1] for r in rows)
    ads = sum(r[2] for r in rows)
    with_posts = [r for r in rows if r[1]]
    lines = [f"unread {total} posts in {len(with_posts)} channels (ads hidden: {ads})"]
    groups: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for name, posts, _, grps in with_posts:  # already sorted by posts desc, name
        for grp in grps or ["no group"]:
            groups[grp].append((name, posts))
    ranked = sorted(groups.items(), key=lambda g: (-sum(n for _, n in g[1]), g[0]))
    for grp, chans in ranked:
        listed = ", ".join(f"{name} {n}" for name, n in chans)
        lines.append(f"  {grp} {sum(n for _, n in chans)}: {listed}")
    return lines


async def _errors(conn: AsyncConnection, now: datetime) -> str:
    cur = await conn.execute(ERRORS)
    errors = ", ".join(f"{name} ({error})" for name, error in await cur.fetchall()) or "none"
    stale = await get_state(conn, "pass_stale_min")
    last = await get_state(conn, "last_pass")
    idle = last is None or (now - _at(last["at"])).total_seconds() >= stale * 60
    return f"errors: {errors}{SEP}collector idle > {stale} min: {'yes' if idle else 'no'}"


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


async def render(conn: AsyncConnection, now: datetime) -> str:
    """The status text at the UTC moment `now`, cut to `state.page_chars`."""
    tz = await local_tz(conn)
    lines = [
        await _head(conn, now, tz),
        *await _unread(conn),
        await _errors(conn, now),
        await _forecasts(conn, now.astimezone(tz).date()),
        await _memory(conn),
    ]
    out = "\n".join(lines)
    limit = await get_state(conn, "page_chars")
    return out if len(out) <= limit else cut(out, limit - len(f" [cut, {len(out)}]"))


async def status(conn: AsyncConnection) -> str:
    """Start every reading here. Shows collector health, backup age, unread posts by group and
    channel, channel errors, overdue forecasts and memory that needs compaction."""
    return await render(conn, _utcnow())
