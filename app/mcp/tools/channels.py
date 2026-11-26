"""`channels`: list the channels or change one (concept «MCP-сервер» → «`channels`»,
«Коллектор» → «Состояния канала»).

    channels 3: new 1, active 1, error 1
    #1 econ_x · Экономист · active · Экономика · side ru_state · unread 12 · last post 2026-11-24
    #2 · new · Китай · side cn · unread 0
    OK: #2 added, place in queue 1, joins left in 24 h: 9 of 10
    OK: econ_x active → paused

Writes only status, groups and side; never deletes a channel and never shows its invite.
Moves: pause active → paused; resume paused → active, error or archived → new (error cleared);
archive any → archived. A channel that becomes `new` wakes the collector (`NOTIFY`).
"""

from psycopg import AsyncConnection

from app.common.dates import local_tz, show_day
from app.common.refs import resolve_channel
from app.common.state import get_state
from app.common.targets import ADD_GROUP, NOTIFY, add_target, parse
from app.mcp.errors import ToolError, tool_errors
from app.mcp.formatters import SEP, cut, ok
from app.mcp.tools.status import DUP_HIDDEN, POST_KEY, READER

STATUSES = ("new", "joining", "active", "paused", "error", "archived")
# action -> {status before: status after}; a status not listed is left as it is.
MOVES = {
    "pause": {"active": "paused"},
    "resume": {"paused": "active", "error": "new", "archived": "new"},
    "archive": {s: "archived" for s in STATUSES if s != "archived"},
}
ACTIONS = ("list", "add", *MOVES, "set_groups", "set_side")

# Never selects `invite`: it is a secret.
LIST = f"""
SELECT c.id, c.username, c.title, c.status, c.side, c.error,
       ARRAY(SELECT grp FROM channel_groups g WHERE g.channel_id = c.id),
       (SELECT count(DISTINCT {POST_KEY}) FROM posts p
        LEFT JOIN read_state r ON r.channel_id = p.channel_id AND r.reader_id = {READER}
        WHERE p.channel_id = c.id AND p.msg_id > COALESCE(r.read_until_id, 0)
          AND p.deleted_at IS NULL AND NOT p.is_ad AND NOT {DUP_HIDDEN}),
       (SELECT max(p.date) FROM posts p WHERE p.channel_id = c.id AND p.deleted_at IS NULL)
FROM channels c ORDER BY c.id
"""
CHANNEL = "SELECT COALESCE(username, title, '#' || id), status FROM channels WHERE id = %s"
MOVE = """
UPDATE channels SET status = %(to)s, error = CASE WHEN %(clear)s THEN NULL ELSE error END
WHERE id = %(id)s
"""
QUEUE = "SELECT count(*) FROM channels WHERE status = 'new' AND id <= %s"
# The collector's join limit: real joins (`joined_at`) in the rolling 24 h.
JOINED_24H = "SELECT count(*) FROM channels WHERE joined_at > now() - interval '24 hours'"
SET_SIDE = "UPDATE channels SET side = %s WHERE id = %s"
DROP_GROUPS = "DELETE FROM channel_groups WHERE channel_id = %s AND grp <> ALL(%s::text[])"


def _groups(groups: list[str] | None) -> list[str]:
    """Stripped, unique, non-empty group names in the given order."""
    return list(dict.fromkeys(g.strip() for g in groups or () if g.strip()))


async def _list(conn: AsyncConnection) -> str:
    tz = await local_tz(conn)
    rows = await (await conn.execute(LIST)).fetchall()
    counts = {s: sum(1 for r in rows if r[3] == s) for s in STATUSES}
    by_status = ", ".join(f"{s} {n}" for s, n in counts.items() if n)
    lines = [f"channels {len(rows)}" + (f": {by_status}" if by_status else "")]
    for cid, username, title, status, side, error, groups, unread, last in rows:
        parts = [f"#{cid}" + (f" {username}" if username else "")]
        if title:
            parts.append(title)
        parts.append(status)
        if groups:
            parts.append(", ".join(sorted(groups)))
        if side:
            parts.append(f"side {side}")
        parts.append(f"unread {unread}")
        if last:
            parts.append(f"last post {show_day(last, tz)}")
        if error:
            parts.append(f"error {error}")
        lines.append(SEP.join(parts))
    out = "\n".join(lines)
    limit = await get_state(conn, "page_chars")
    return out if len(out) <= limit else cut(out, limit - len(f" [cut, {len(out)}]"))


async def _queued(conn: AsyncConnection, channel_id: int) -> list[str]:
    """Answer parts for a channel that became `new`; wakes the collector at commit."""
    await conn.execute(NOTIFY)
    place = (await (await conn.execute(QUEUE, (channel_id,))).fetchone())[0]
    joined = (await (await conn.execute(JOINED_24H)).fetchone())[0]
    per_day = await get_state(conn, "join_per_day")
    return [
        f"place in queue {place}",
        f"joins left in 24 h: {max(per_day - joined, 0)} of {per_day}",
    ]


async def _add(
    conn: AsyncConnection, target: str, groups: list[str] | None, side: str | None
) -> str:
    try:
        parsed = parse(target)
    except ValueError:  # the text may hold an invite: never echoed
        raise ToolError(
            "bad_args",
            "target is not a channel username or invite link",
            "Pass @name, t.me/name, https://t.me/+hash or t.me/joinchat/hash",
        ) from None
    channel_id, name, added = await add_target(conn, parsed, _groups(groups), side)
    if added:
        return ok(f"{name} added", *await _queued(conn, channel_id))
    status = (await (await conn.execute(CHANNEL, (channel_id,))).fetchone())[1]
    return ok(f"{name} already known, status {status}")


async def _move(conn: AsyncConnection, action: str, channel_id: int) -> str:
    name, status = await (await conn.execute(CHANNEL, (channel_id,))).fetchone()
    to = MOVES[action].get(status)
    if to is None:
        if action == "pause" and status != "paused":
            raise ToolError(
                "bad_args",
                f"{name} is {status}, only an active channel can be paused",
                "Archive it to stop it, or pause it once it is active",
            )
        return ok(f"{name} already {status}")
    await conn.execute(MOVE, {"to": to, "clear": action == "resume", "id": channel_id})
    parts = [f"{name} {status} → {to}"]
    if to == "new":
        parts += await _queued(conn, channel_id)
    elif to == "archived":
        parts.append("the collector leaves it, posts and memory stay")
    return ok(*parts)


@tool_errors
async def channels(
    conn: AsyncConnection,
    action: str = "list",
    target: str | None = None,
    groups: list[str] | None = None,
    side: str | None = None,
) -> str:
    """List channels (status, groups, side, unread, errors) or change one: add by @name or invite
    link, pause, resume, archive, set_groups, set_side. Nothing is deleted."""
    if action not in ACTIONS:
        raise ToolError("bad_args", "unknown action", f"Use one of {', '.join(ACTIONS)}")
    if action == "list":
        return await _list(conn)
    if not (target or "").strip():
        raise ToolError(
            "bad_args",
            f"{action} needs a target",
            "Pass @name, t.me/name or #id from channels(action=list)",
        )
    if action == "set_side" and side is None:
        raise ToolError("bad_args", "set_side needs side", "Pass a side; an empty one clears it")
    if action == "set_groups" and groups is None:
        raise ToolError(
            "bad_args", "set_groups needs groups", "Pass the full list; an empty list clears them"
        )
    side = (side or "").strip() or None
    if action == "add":
        return await _add(conn, target, groups, side)
    channel_id = await resolve_channel(conn, target)
    if channel_id is None:
        raise ToolError("bad_args", "_global is not a channel", "Pass a channel name or #id")
    if action in MOVES:
        return await _move(conn, action, channel_id)
    name = (await (await conn.execute(CHANNEL, (channel_id,))).fetchone())[0]
    if action == "set_side":
        await conn.execute(SET_SIDE, (side, channel_id))
        return ok(f"{name} side {side or 'cleared'}")
    names = _groups(groups)
    await conn.execute(DROP_GROUPS, (channel_id, names))
    for grp in names:
        await conn.execute(ADD_GROUP, (channel_id, grp))
    return ok(f"{name} groups: {', '.join(sorted(names)) or 'none'}")
