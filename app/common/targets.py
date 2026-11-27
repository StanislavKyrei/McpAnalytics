"""Channel targets as people write them: `@x`, `x`, `t.me/x`, `https://t.me/+hash`,
`t.me/joinchat/hash`.

Used by the channel import (`app/cli/import_channels.py`), the `channels` tool (`add_target`)
and the collector (`invite_hash`). An invite hash is a secret: it is kept out of `repr` and
never put in error texts.
"""

import re
from dataclasses import dataclass, field

from psycopg import AsyncConnection

# Wakes the collector (`app.collector.poll.CHANNEL`); sent at commit.
NOTIFY = "NOTIFY channel_changed"
FIND = """
SELECT id, COALESCE(username, title, '#' || id) FROM channels
WHERE lower(username) = lower(%(username)s::text) OR invite = %(invite)s::text
ORDER BY id LIMIT 1
"""
ADD = """
INSERT INTO channels (username, invite, side, history_days)
VALUES (%(username)s, %(invite)s, %(side)s, %(history_days)s)
ON CONFLICT DO NOTHING
RETURNING id, COALESCE(username, title, '#' || id)
"""
SET_SIDE = "UPDATE channels SET side = %s WHERE id = %s"
ADD_GROUP = "INSERT INTO channel_groups (channel_id, grp) VALUES (%s, %s) ON CONFLICT DO NOTHING"

LINK = re.compile(r"(?:https?://)?(?:www\.)?(?:t|telegram)\.me/(.*)", re.IGNORECASE)
USERNAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{3,31}")
HASH = re.compile(r"[A-Za-z0-9_-]+")
BAD = (
    "not a channel username or invite link. "
    "Use @name, name, t.me/name, https://t.me/+hash or t.me/joinchat/hash"
)


@dataclass(frozen=True)
class Target:
    """Exactly one of `username` (without `@`) and `invite` (the hash only) is set."""

    username: str | None = None
    invite: str | None = field(default=None, repr=False)


def invite_hash(invite: str) -> str:
    """The hash of `https://t.me/+HASH`, `t.me/joinchat/HASH`, `+HASH` or `HASH`."""
    return invite.strip().rstrip("/").rsplit("/", 1)[-1].removeprefix("+")


def parse(text: str) -> Target:
    """`Target` of one written channel; `ValueError(BAD)` (without the text) otherwise."""
    s = text.strip()
    link = LINK.fullmatch(s)
    if link:
        path = link[1].rstrip("/")
        head, _, rest = path.partition("/")
        if head.startswith("+") or head.lower() == "joinchat":
            hash_ = rest if head.lower() == "joinchat" else ("" if rest else head[1:])
            if HASH.fullmatch(hash_):
                return Target(invite=hash_)
            raise ValueError(BAD)
    else:
        path = s.removeprefix("@")
    if USERNAME.fullmatch(path):
        return Target(username=path)
    raise ValueError(BAD)


async def add_target(
    conn: AsyncConnection,
    target: Target,
    groups: list[str],
    side: str | None,
    history_days: int | None = None,
) -> tuple[int, str, bool]:
    """(id, name, added): a channel known by `lower(username)` or invite hash, else a new row
    with status `new` and `history_days`. A known one keeps its status and `history_days` and
    gets a non-empty `side`; `groups` are added, never removed. The name is never the invite.
    A row a concurrent add commits between `FIND` and `ADD` counts as known (`ON CONFLICT DO
    NOTHING`, then `FIND` again). No `NOTIFY`: the caller sends it."""
    keys = {
        "username": target.username,
        "invite": target.invite,
        "side": side,
        "history_days": history_days,
    }
    found = await (await conn.execute(FIND, keys)).fetchone()
    added = None if found else await (await conn.execute(ADD, keys)).fetchone()
    if added:
        channel_id, name = added
    else:  # known, or committed by a concurrent add after FIND (N23): found again
        channel_id, name = found or await (await conn.execute(FIND, keys)).fetchone()
        if side:
            await conn.execute(SET_SIDE, (side, channel_id))
    for grp in groups:
        await conn.execute(ADD_GROUP, (channel_id, grp))
    return channel_id, name, added is not None
