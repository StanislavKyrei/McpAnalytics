"""`channels`: list the channels or change one (concept «MCP server» → «`channels`»,
«Collector» → «Channel states»).

    channels 3: new 2, active 1
    #1 econ_x · Экономист · active · member · Экономика · side ru_state · unread 12
    #2 · new · to identify · Китай · side cn · unread 0
    #6 later_z · new · in queue 1 · join flood until 14:05 · unread 0
    OK: #2 added, to identify, joins left in 24 h: 14 of 15
    OK: econ_x active → paused

`add` takes one `target` or up to 30 `targets` (a numbered line each); `history_days` goes
only to a new row. Writes only status, groups, side and a new row's `history_days`; never
deletes a channel and never shows its invite.
Moves: pause active → paused; resume paused → active (not a member → new), error or archived
→ new (error cleared); archive any → archived. A channel that becomes `new` wakes the
collector (`NOTIFY`).
"""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

from app.common.dates import local_tz, show_day
from app.common.refs import resolve_channel
from app.common.state import get_page_chars, get_state
from app.common.targets import ADD_GROUP, NOTIFY, add_target, parse
from app.mcp.errors import ToolError, tool_errors
from app.mcp.formatters import SEP, cut, ok
from app.mcp.tools.status import (
    DUP_HIDDEN,
    JOINED_24H,
    POST_KEY,
    QUEUED,
    READABLE,
    READER,
    REQUESTED,
    TO_IDENTIFY,
    _at,
    _clock,
)
from app.oauth.scopes import require_scope

STATUSES = ("new", "joining", "active", "paused", "error", "archived")
# action -> {status before: status after}; a status not listed is left as it is.
MOVES = {
    "pause": {"active": "paused"},
    "resume": {"paused": "active", "error": "new", "archived": "new"},
    "archive": {s: "archived" for s in STATUSES if s != "archived"},
}
ACTIONS = ("list", "add", *MOVES, "set_groups", "set_side")
TARGETS_MAX = 30  # concept «Tools»: `targets` (1–30)
HISTORY_DAYS_MAX = 365  # = `channels.history_days` CHECK (migration 004)

# Never selects `invite`: it is a secret. `unread` = the `status` count (`only` NULL: duplicates of
# any unread original hidden), 0 unless `READABLE`; the mark is looked up first, so
# `UNIQUE (channel_id, msg_id)` bounds the scan to the unread range. `waits`: in the join queue
# (`queued`), not identified yet (`to identify`), else NULL.
LIST = f"""
SELECT c.id, c.username, c.title, c.status, c.side, c.error, c.member,
       CASE WHEN {QUEUED} THEN 'queued' WHEN {TO_IDENTIFY} THEN 'to identify' END,
       ARRAY(SELECT grp FROM channel_groups g WHERE g.channel_id = c.id),
       (SELECT count(DISTINCT {POST_KEY}) FROM posts p
        WHERE {READABLE} AND p.channel_id = c.id
          AND p.msg_id > COALESCE((SELECT r.read_until_id FROM read_state r
                                   WHERE r.channel_id = c.id AND r.reader_id = {READER}), 0)
          AND p.deleted_at IS NULL AND NOT p.is_ad AND NOT {DUP_HIDDEN}),
       (SELECT max(p.date) FROM posts p WHERE p.channel_id = c.id AND p.deleted_at IS NULL)
FROM channels c ORDER BY c.id
"""
CHANNEL = "SELECT COALESCE(username, title, '#' || id), status, member FROM channels WHERE id = %s"
MOVE = """
UPDATE channels SET status = %(to)s, error = CASE WHEN %(clear)s THEN NULL ELSE error END
WHERE id = %(id)s
"""
# One channel: (not identified yet, its place by id among the identified join queue).
PLACE = f"""
SELECT {TO_IDENTIFY}, (SELECT count(*) FROM channels c WHERE {QUEUED} AND c.id <= %(id)s)
FROM channels c WHERE c.id = %(id)s
"""
SET_SIDE = "UPDATE channels SET side = %s WHERE id = %s"
DROP_GROUPS = "DELETE FROM channel_groups WHERE channel_id = %s AND grp <> ALL(%s::text[])"


def _groups(groups: list[str] | None) -> list[str]:
    """Stripped, unique, non-empty group names in the given order."""
    return list(dict.fromkeys(g.strip() for g in groups or () if g.strip()))


async def _wait(conn: AsyncConnection, now: datetime, tz: ZoneInfo) -> str:
    """Why the queue does not move now: the join flood pause, else the 24 h limit, else ''."""
    flood = _at(await get_state(conn, "join_flood_until"))
    if flood and flood > now:
        return f"join flood until {_clock(flood, now, tz)}"
    joined = (await (await conn.execute(JOINED_24H)).fetchone())[0]
    return "join waits: limit" if joined >= await get_state(conn, "join_per_day") else ""


async def _list(conn: AsyncConnection, now: datetime) -> str:
    tz = await local_tz(conn)
    rows = await (await conn.execute(LIST, {"only": None})).fetchall()
    wait = await _wait(conn, now, tz)
    counts = {s: sum(1 for r in rows if r[3] == s) for s in STATUSES}
    by_status = ", ".join(f"{s} {n}" for s, n in counts.items() if n)
    lines = [f"channels {len(rows)}" + (f": {by_status}" if by_status else "")]
    place = 0
    for cid, username, title, status, side, error, member, waits, groups, unread, last in rows:
        parts = [f"#{cid}" + (f" {username}" if username else "")]
        if title:
            parts.append(title)
        parts.append(status)
        if member:
            parts.append("member")
        elif waits == "queued":
            place += 1
            parts.append(f"in queue {place}")
            if wait:
                parts.append(wait)
        elif waits:  # to identify: looked up first, join waits do not hold it (N33)
            parts.append(waits)
        elif status in ("new", "joining") and error == REQUESTED:
            parts.append("request pending")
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
    limit = await get_page_chars(conn)
    return out if len(out) <= limit else cut(out, limit - len(f" [cut, {len(out)}]"))


async def _place(conn: AsyncConnection, channel_id: int) -> str:
    unknown, place = await (await conn.execute(PLACE, {"id": channel_id})).fetchone()
    return "to identify" if unknown else f"place in queue {place}"


async def _left(conn: AsyncConnection) -> str:
    joined = (await (await conn.execute(JOINED_24H)).fetchone())[0]
    per_day = await get_state(conn, "join_per_day")
    return f"joins left in 24 h: {max(per_day - joined, 0)} of {per_day}"


async def _queued(conn: AsyncConnection, channel_id: int) -> list[str]:
    """Answer parts for a channel that became `new`; wakes the collector at commit."""
    await conn.execute(NOTIFY)
    return [await _place(conn, channel_id), await _left(conn)]


async def _target(
    conn: AsyncConnection,
    target: str,
    groups: list[str],
    side: str | None,
    history_days: int | None,
) -> tuple[int, str, bool]:
    """(id, answer part, added) of one `add` target; a bad one → `ToolError`, not echoed."""
    try:
        parsed = parse(target)
    except ValueError:  # the text may hold an invite: never echoed
        raise ToolError(
            "bad_args",
            "target is not a channel username or invite link",
            "Pass @name, t.me/name, https://t.me/+hash or t.me/joinchat/hash",
        ) from None
    channel_id, name, added = await add_target(conn, parsed, groups, side, history_days)
    if added:
        return channel_id, f"{name} added", True
    status = (await (await conn.execute(CHANNEL, (channel_id,))).fetchone())[1]
    kept = ", history_days unchanged" if history_days is not None else ""
    return channel_id, f"{name} already known, status {status}{kept}", False


async def _add(
    conn: AsyncConnection,
    target: str,
    groups: list[str] | None,
    side: str | None,
    history_days: int | None,
) -> str:
    channel_id, part, added = await _target(conn, target, _groups(groups), side, history_days)
    return ok(part, *await _queued(conn, channel_id)) if added else ok(part)


async def _add_many(
    conn: AsyncConnection,
    targets: list[str],
    groups: list[str] | None,
    side: str | None,
    history_days: int | None,
) -> str:
    """A numbered line per target; a bad one does not stop the others. ≤ 30 short lines stay
    far below `page_chars`."""
    lines, added, bad, names = [], 0, 0, _groups(groups)
    for n, target in enumerate(targets, 1):
        try:
            channel_id, part, new = await _target(conn, target, names, side, history_days)
        except ToolError as error:
            bad += 1
            lines.append(f"{n}. {error}")
            continue
        if new:
            added += 1
            part += f", {await _place(conn, channel_id)}"
        lines.append(f"{n}. {part}")
    if added:
        await conn.execute(NOTIFY)
    known = len(targets) - added - bad
    head = ok(f"{len(targets)} targets: {added} added, {known} already known, {bad} bad")
    per_pass = await get_state(conn, "join_per_pass")
    return "\n".join([head, *lines, f"{await _left(conn)}, {per_pass} per pass"])


async def _move(conn: AsyncConnection, action: str, channel_id: int) -> str:
    name, status, member = await (await conn.execute(CHANNEL, (channel_id,))).fetchone()
    # A paused channel the account has left (recheck) goes back to the join queue.
    rejoin = action == "resume" and status == "paused" and not member
    to = "new" if rejoin else MOVES[action].get(status)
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
    targets: list[str] | None = None,
    history_days: int | None = None,
) -> str:
    """List channels (status, groups, side, unread, errors) or change one: add by @name or invite
    link (targets: up to 30), pause, resume, archive, set_groups, set_side. Nothing is deleted."""
    if action not in ACTIONS:
        raise ToolError("bad_args", "unknown action", f"Use one of {', '.join(ACTIONS)}")
    require_scope("channels", action)
    if action == "list":
        return await _list(conn, datetime.now(UTC))
    if action != "add" and (targets is not None or history_days is not None):
        raise ToolError(
            "bad_args", "targets and history_days are only for add", "Pass them with action=add"
        )
    if history_days is not None and not 1 <= history_days <= HISTORY_DAYS_MAX:
        raise ToolError(
            "bad_args", "history_days is out of range", f"Pass 1 to {HISTORY_DAYS_MAX} days"
        )
    if targets is not None:
        if target is not None:
            raise ToolError("bad_args", "add takes target or targets, not both", "Pass one")
        if not 1 <= len(targets) <= TARGETS_MAX:
            raise ToolError(
                "bad_args",
                f"targets has {len(targets)} entries",
                f"Pass 1 to {TARGETS_MAX} targets, split a longer list",
            )
        return await _add_many(conn, targets, groups, (side or "").strip() or None, history_days)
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
        return await _add(conn, target, groups, side, history_days)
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
