"""Post refs and channel names on tool input (concept «MCP-сервер» -> «Общие правила»).

A ref is the path of the post link (link = `https://t.me/` + ref): `econ_x/4512`, or
`c/<tg_id>/45` for a channel without a username. A username the channel had before
(`old_usernames`) still resolves. The ref format is a contract: memory and open chats keep
refs. Input that does not parse is never echoed in errors (it may be an invite link).
"""

import re

from psycopg import AsyncConnection

from app.common.errors import ToolError
from app.common.targets import LINK, USERNAME, parse

GLOBAL = "_global"  # channel input meaning the memory about everything (channel_id NULL)
REF = re.compile(rf"(?:c/([0-9]+)|({USERNAME.pattern}))/([0-9]+)")
REF_IN_TEXT = re.compile(rf"(?<!\w)(?:c/[0-9]+|{USERNAME.pattern})/[0-9]+(?!\w)")
INTERNAL_ID = re.compile(r"#?([0-9]{1,18})")

# The current username wins over an old one that another channel had before.
BY_USERNAME = """
SELECT id FROM channels
WHERE lower(username) = lower(%(n)s)
   OR lower(%(n)s) = ANY (SELECT lower(u) FROM unnest(old_usernames) u)
ORDER BY lower(username) IS NOT DISTINCT FROM lower(%(n)s) DESC, id
LIMIT 1
"""


def ref_of(username: str | None, tg_id: int | None, msg_id: int) -> str:
    """The ref of a post: `username/msg_id`, else `c/tg_id/msg_id`."""
    if username:
        return f"{username}/{msg_id}"
    if tg_id is None:
        raise ValueError("A channel without username and tg_id has no post refs.")
    return f"c/{tg_id}/{msg_id}"


def find_refs(text: str) -> list[str]:
    """Refs written in a text (also inside `t.me` links), unique, in order of appearance."""
    return list(dict.fromkeys(REF_IN_TEXT.findall(text)))


async def _by_username(conn: AsyncConnection, name: str) -> int | None:
    row = await (await conn.execute(BY_USERNAME, {"n": name})).fetchone()
    return row[0] if row else None


async def _by_column(conn: AsyncConnection, column: str, value: int) -> int | None:
    row = await (
        await conn.execute(f"SELECT id FROM channels WHERE {column} = %s", (value,))
    ).fetchone()
    return row[0] if row else None


async def resolve_ref(conn: AsyncConnection, text: str) -> tuple[int, int]:
    """`(channel_id, msg_id)` of a ref (`name/45`, `c/<tg_id>/45`, also as a `t.me` link).

    Raises `ToolError(unknown_ref)` if it does not parse or names no known channel; whether
    the post exists is the caller's check.
    """
    s = text.strip().removeprefix("@")
    link = LINK.fullmatch(s)
    m = REF.fullmatch((link[1] if link else s).rstrip("/"))
    if not m:
        raise ToolError(
            "unknown_ref", "not a post ref", "Pass refs as tools show them: name/45 or c/<id>/45"
        )
    tg_id, name, msg_id = m.groups()
    if name:
        channel_id = await _by_username(conn, name)
    else:
        channel_id = await _by_column(conn, "tg_id", int(tg_id))
    if channel_id is None:
        raise ToolError(
            "unknown_ref", f"{m[0]} names no known channel", "Pass refs exactly as tools show them"
        )
    return channel_id, int(msg_id)


async def resolve_channel(conn: AsyncConnection, text: str) -> int | None:
    """Channel id for `@x`, `x`, `t.me/x`, an old username, the internal id (`12` or `#12`);
    `None` for `_global`. Raises `ToolError(unknown_channel)` otherwise.
    """
    s = text.strip()
    if s == GLOBAL:
        return None
    channel_id, shown = None, "with this name"
    if m := INTERNAL_ID.fullmatch(s):
        shown = f"#{m[1]}"
        channel_id = await _by_column(conn, "id", int(m[1]))
    else:
        try:
            target = parse(s)
        except ValueError:
            target = None
        if target and target.username:
            shown = target.username
            channel_id = await _by_username(conn, target.username)
    if channel_id is None:
        raise ToolError(
            "unknown_channel",
            f"no channel {shown}",
            "Pass @name, t.me/name or the id from channels(), or _global",
        )
    return channel_id
