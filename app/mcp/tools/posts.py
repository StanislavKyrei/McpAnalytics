"""`get_posts` and `channel_posts` (concept «MCP-сервер» → «`get_posts`, `channel_posts`, …»).

`get_posts(refs)`: each asked post in full, in the order asked (an album once, all its parts):

    [econ_x/4512] 2026-11-24 14:05 · views 12k · forwards 340 · forward of china_w/7701 · edited
    > Full text of the post.
      also: rates_y/881, macro_z/90
    left 2: econ_x/4520, rates_y/9. Call get_posts again with these refs

Notes: `forward of <ref>` (Telegram forward source; a channel not in the archive shows as
`c/<tg_id>/<msg_id>`), else `repost of <ref>` (a reprint, `dup_of`), then `ad`, `edited`,
`deleted`. `also:` = the not deleted posts with `dup_of` = it (who else reposted it). The last
line is there only when the posts do not fit `state.page_chars`.

`channel_posts(channel, since, until, mode, cursor)`: the channel's posts dated in
`[since, until)` in msg_id (= time) order, read marks ignored, no ads or deleted posts; a page
as `fetch_new` (header, channel line with the card head, albums, `also:`, `repost of`,
resonance), the cursor holds this channel's last msg_id given, the page number and kind `chan`.
"""

from collections import defaultdict
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection
from psycopg.rows import namedtuple_row

from app.common.cursor import encode_cursor, read_cursor
from app.common.dates import local_tz, parse_local
from app.common.refs import ref_of, resolve_channel, resolve_ref
from app.common.state import get_page_chars, get_state
from app.mcp.errors import ToolError, tool_errors
from app.mcp.formatters import Page, media_of, post_block, post_head, post_text
from app.mcp.tools.fetch_new import _block, _Channel, _info, _links, _Post
from app.mcp.tools.status import NAME, POST_KEY

REFS_MAX = 20  # concept «Инструменты»: `refs` (1–20)
# No post block is shorter, so a page holds at most `page_chars // MIN_BLOCK` posts.
MIN_BLOCK = len("[x/1] 11-24 14:05\n")

# Every part of each asked post (an album: all parts), with the forward source and the original
# of a reprint; an asked post that is not stored gives one row with `q.id` NULL.
GET = """
WITH asked AS (
  SELECT * FROM unnest(%(ids)s::bigint[], %(msgs)s::bigint[]) WITH ORDINALITY
    AS a(channel_id, msg_id, i)
)
SELECT a.i, c.username, c.tg_id, a.msg_id AS asked,
       q.id, q.msg_id, q.date, q.text, q.media_kind AS media, q.views, q.forwards, q.is_ad AS ad,
       q.edited_at IS NOT NULL AS edited, q.deleted_at IS NOT NULL AS deleted,
       f.username AS fwd_username, q.fwd_from_chat_id AS fwd_chat, q.fwd_from_msg_id AS fwd_msg,
       oc.username AS orig_username, oc.tg_id AS orig_tg_id, o.msg_id AS orig_msg
FROM asked a
JOIN channels c ON c.id = a.channel_id
LEFT JOIN posts p ON p.channel_id = a.channel_id AND p.msg_id = a.msg_id
LEFT JOIN posts q ON q.channel_id = p.channel_id AND (q.id = p.id OR q.grouped_id = p.grouped_id)
LEFT JOIN channels f ON f.tg_id = q.fwd_from_chat_id
LEFT JOIN posts o ON o.id = q.dup_of
LEFT JOIN channels oc ON oc.id = o.channel_id
ORDER BY a.i, q.msg_id
"""

# Who else posted it: the not deleted duplicates of the given posts.
ALSO = """
SELECT d.dup_of, c.username, c.tg_id, d.msg_id
FROM posts d JOIN channels c ON c.id = d.channel_id
WHERE d.dup_of = ANY(%s::bigint[]) AND d.deleted_at IS NULL
ORDER BY d.date, d.id
"""

# The first `quota` posts (albums as one) of the channel in the period above the cursor mark;
# `total` = all of them.
PERIOD = f"""
WITH sel AS (
  SELECT p.id, p.dup_of, p.msg_id, p.date, p.text, p.media_kind, p.views, p.views_updated_at,
         {POST_KEY} AS key
  FROM posts p
  WHERE p.channel_id = %(cid)s AND p.msg_id > %(mark)s AND NOT p.is_ad AND p.deleted_at IS NULL
    AND (%(since)s::timestamptz IS NULL OR p.date >= %(since)s)
    AND (%(until)s::timestamptz IS NULL OR p.date < %(until)s)
),
units AS (
  SELECT key, row_number() OVER (ORDER BY min(msg_id)) AS n, count(*) OVER () AS total
  FROM sel GROUP BY key
)
SELECT u.n, u.total, s.id, s.dup_of, s.msg_id, s.date, s.text, s.media_kind, s.views,
       s.views_updated_at
FROM sel s JOIN units u ON u.key = s.key
WHERE u.n <= %(quota)s
ORDER BY u.n, s.msg_id
"""


def _get_block(unit: list, also: dict[int, list[str]], tz: ZoneInfo) -> str:
    """One asked post (rows of `GET`): the head of its first part, the texts of all parts,
    `also:`."""
    first = unit[0]
    notes = []
    fwd = next((r for r in unit if r.fwd_chat is not None and r.fwd_msg is not None), None)
    orig = next((r for r in unit if r.orig_msg is not None), None)
    if fwd:
        notes.append(f"forward of {ref_of(fwd.fwd_username, fwd.fwd_chat, fwd.fwd_msg)}")
    elif orig:
        notes.append(f"repost of {ref_of(orig.orig_username, orig.orig_tg_id, orig.orig_msg)}")
    notes += [n for n in ("ad", "edited", "deleted") if any(getattr(r, n) for r in unit)]
    head = post_head(
        ref_of(first.username, first.tg_id, first.msg_id),
        first.date,
        tz,
        views=first.views,
        forwards=first.forwards,
        media=media_of([r.media for r in unit]),
        notes=notes,
        full_date=True,
    )
    text = "\n".join(r.text.strip() for r in unit if r.text.strip())
    return post_block(head, text, [ref for r in unit for ref in also[r.id]])


@tool_errors
async def get_posts(conn: AsyncConnection, refs: list[str]) -> str:
    """Posts by ref in full: date, views, forwards, edited/deleted marks, the forward source and
    who else reposted them. Pass 1 to 20 refs as tools show them (econ_x/4512)."""
    if not 1 <= len(refs) <= REFS_MAX:
        raise ToolError("bad_args", f"refs has {len(refs)} items", f"Pass 1 to {REFS_MAX} refs")
    asked = list(dict.fromkeys([await resolve_ref(conn, r) for r in refs]))
    cur = conn.cursor(row_factory=namedtuple_row)
    await cur.execute(GET, {"ids": [a[0] for a in asked], "msgs": [a[1] for a in asked]})
    by_ask: dict[int, list] = defaultdict(list)
    for row in await cur.fetchall():
        if row.id is None:
            raise ToolError(
                "unknown_ref",
                f"{ref_of(row.username, row.tg_id, row.asked)} is not in the archive",
                "Pass refs exactly as tools show them, or find posts with search()",
            )
        by_ask[row.i].append(row)
    units: dict[str, list] = {}  # by the ref of the first part: an album once
    for parts in by_ask.values():
        units.setdefault(ref_of(parts[0].username, parts[0].tg_id, parts[0].msg_id), parts)

    ids = [r.id for parts in units.values() for r in parts]
    also: dict[int, list[str]] = defaultdict(list)
    for dup_of, username, tg_id, msg_id in await (await conn.execute(ALSO, (ids,))).fetchall():
        also[dup_of].append(ref_of(username, tg_id, msg_id))

    tz = await local_tz(conn)
    tail = "left {}: {}. Call get_posts again with these refs"
    # Room for the tail is reserved as if it were the page header's cursor.
    page = Page(await get_page_chars(conn), tail.format(len(units), ", ".join(units)))
    rest = list(units)
    for ref, parts in units.items():
        if not page.add(_get_block(parts, also, tz)):
            break
        rest.remove(ref)
    return "\n".join(page.blocks + ([tail.format(len(rest), ", ".join(rest))] if rest else []))


async def render_channel(
    conn: AsyncConnection,
    now: datetime,
    channel: str,
    since: str | None = None,
    until: str | None = None,
    mode: str = "brief",
    cursor: str | None = None,
) -> str:
    """The `channel_posts` page at the UTC moment `now` (the median of resonance depends on it)."""
    mode_chars = await get_state(conn, "mode_chars")
    post_text("", mode, mode_chars)  # an unknown mode fails before any work
    marks, last_page = read_cursor(cursor, "chan")[:2]
    number = last_page + 1
    cid = await resolve_channel(conn, channel)
    if cid is None:
        raise ToolError("bad_args", "_global has no posts", "Pass a channel name")
    if marks.keys() - {cid}:
        raise ToolError(
            "bad_cursor",
            "the cursor is not of this channel's posts",
            "Pass the cursor of the last channel_posts page of this channel, or omit it",
        )
    tz = await local_tz(conn)
    start = parse_local(since, tz, "since") if since else None
    end = parse_local(until, tz, "until") if until else None
    if start and end and start >= end:
        raise ToolError("bad_args", "since is not before until", "Pass since earlier than until")

    page_chars = await get_page_chars(conn)
    row = await (
        await conn.execute(
            f"SELECT {NAME}, c.username, c.tg_id FROM channels c WHERE c.id = %s", (cid,)
        )
    ).fetchone()
    mark = marks.get(cid, 0)
    ch = _Channel(*row, total=0, top=mark)
    args = {
        "cid": cid,
        "mark": mark,
        "since": start,
        "until": end,
        "quota": page_chars // MIN_BLOCK,
    }
    for n, total, *post in await (await conn.execute(PERIOD, args)).fetchall():
        ch.total = total
        if len(ch.units) < n:
            ch.units.append([])
        ch.units[-1].append(_Post(*post))
        ch.top = post[2]
    chans = {cid: ch}
    await _info(conn, chans, now)
    await _links(conn, chans)

    page = Page(page_chars, encode_cursor({cid: ch.top}, number, "chan"))
    out = dict(marks)
    for unit in ch.units:
        block = _block(ch, unit, mode, mode_chars, tz)
        if not page.add(block if page.posts else f"{ch.line}\n{block}"):
            break
        out[cid] = unit[-1].msg_id
    return page.render(number, ch.total - page.posts, encode_cursor(out, number, "chan"))


@tool_errors
async def channel_posts(
    conn: AsyncConnection,
    channel: str,
    since: str | None = None,
    until: str | None = None,
    mode: str = "brief",
    cursor: str | None = None,
) -> str:
    """A channel's posts with since <= date < until (e.g. 2026-11-24), oldest first, read or
    not; mode brief, full or headlines. While left > 0 call again with the page's cursor."""
    return await render_channel(conn, datetime.now(UTC), channel, since, until, mode, cursor)
