"""`memory_rewrite`: replace a channel's card whole or fold a dossier topic into a summary
(concept «MCP server» → «`memory_rewrite`», «Memory» → «Card template», «Compaction»).

    OK: card saved · econ_x · v1
    OK: card saved · econ_x · v8 · lost refs: econ_x/4100, econ_x/4400
    ERROR version_conflict: the card of econ_x is v8, not v7. …
    OK: summary saved · econ_x · Ставка ЦБ · 2 310 chars · lost refs: econ_x/3900

`kind=card` (`channel`, `text`, `head`?, `version`?): the first card of a channel is written
without `version`; a rewrite passes the version it read (`memory_read`), else
`version_conflict` with the current one. A repeat (the same text and head, the version passed
= the current one or the one before it) writes nothing: `card already saved · <channel> · vN`.
`head` left out keeps the current head (empty for a new card). The replaced version goes to
`card_history` by the DB trigger. `lost refs` = refs of the old card and head missing from the
new ones.

`kind=topic` (`channel`, `text`, `topic`, `covers_until`): adds a `summary` row; the topic is
then read as this summary + the entries after `covers_until` + every shift (the rule of
`memory_common.topic_sizes`), older rows stay in the DB. `lost refs` = refs of the topic's
visible rows before the summary missing from the visible rows after it. Every check runs
before the write.
"""

from collections.abc import Awaitable, Callable
from datetime import date, datetime
from typing import Any

from psycopg import AsyncConnection

from app.common.dates import local_tz, parse_local
from app.common.refs import GLOBAL, find_refs, ref_of, resolve_channel
from app.common.state import get_state
from app.mcp.errors import ToolError, tool_errors
from app.mcp.formatters import SEP, ok, spaced
from app.mcp.memory_common import norm_topic, virtual_topic
from app.mcp.tools.memory_read import TOPIC_ROWS
from app.mcp.tools.status import NAME

# Optional arguments each kind takes (besides `channel` and `text`).
FIELDS = {"card": {"head", "version"}, "topic": {"topic", "covers_until"}}

CHANNEL_NAME = f"SELECT {NAME} FROM channels c WHERE c.id = %s"

# Key 0 = `_global` (channel_id NULL), as in `cards_channel_uq`.
CARD = "SELECT version, text, head FROM cards WHERE COALESCE(channel_id, 0) = %s FOR UPDATE"
CARD_VERSION = "SELECT version FROM cards WHERE COALESCE(channel_id, 0) = %s"
# The BEFORE UPDATE trigger `cards_history_trg` keeps the replaced row in `card_history`.
UPDATE = """
UPDATE cards SET text = %(text)s, head = %(head)s, version = version + 1, updated_at = now()
WHERE COALESCE(channel_id, 0) = %(key)s AND version = %(version)s
RETURNING version
"""
INSERT = """
INSERT INTO cards (channel_id, text, head) VALUES (%(cid)s, %(text)s, %(head)s)
ON CONFLICT DO NOTHING RETURNING version
"""

# Locked till commit: a parallel summary of the topic waits and then compares with this one (N3).
TOPIC_ID = "SELECT id, title FROM topics WHERE norm = %s FOR UPDATE"
SUMMARY = """
INSERT INTO dossier (channel_id, topic_id, kind, date, text, covers_until)
VALUES (%(cid)s, %(tid)s, 'summary', %(day)s, %(text)s, %(covers)s)
"""


# What to do when a text is too long.
SHORTEN = {
    "text": "Fold old journal lines into the line, keep at most 9 theses",
    "head": "Keep the head to 2-4 lines",
}


def _conflict(name: str, current: int | None, given: int | None) -> ToolError:
    if current is None:
        return ToolError(
            "version_conflict",
            f"{name} has no card yet, version {given} was passed",
            "Write the first card without version",
        )
    passed = "no version was passed" if given is None else f"not v{given}"
    return ToolError(
        "version_conflict",
        f"the card of {name} is v{current}, {passed}",
        f"Read it with memory_read(card=full) and rewrite it from v{current}",
    )


def _lost(old: str, new: str) -> list[str]:
    """Refs of the old text missing from the new one (usernames compared case-insensitively)."""
    kept = {ref.lower() for ref in find_refs(new)}
    return [ref for ref in find_refs(old) if ref.lower() not in kept]


async def _card(
    conn: AsyncConnection, cid: int | None, name: str, text: str, args: dict[str, Any]
) -> str:
    """Replace the card (and the head, if given): `card saved · <channel> · v<N>[ · lost refs]`."""
    head, version = args.get("head"), args.get("version")
    if head is not None and not isinstance(head, str):
        raise ToolError("bad_args", "head is not a string", "Pass head as 2-4 lines of text")
    if version is not None and (isinstance(version, bool) or not isinstance(version, int)):
        raise ToolError("bad_args", "version is not a number", "Pass the v<N> memory_read shows")
    for key, value, limit in (
        ("text", text, await get_state(conn, "card_max")),
        ("head", head, await get_state(conn, "head_max")),
    ):
        if value is not None and len(value.strip()) > limit:
            raise ToolError(
                "too_long", f"{key} has {len(value.strip())} chars, over {limit}", SHORTEN[key]
            )
    key = cid or 0
    row = await (await conn.execute(CARD, (key,))).fetchone()
    if row is None:
        if version is not None:
            raise _conflict(name, None, version)
        new_head = (head or "").strip()
        args = {"cid": cid, "text": text, "head": new_head}
        saved = await (await conn.execute(INSERT, args)).fetchone()
        if saved is None:  # written meanwhile by a parallel call
            current = await (await conn.execute(CARD_VERSION, (key,))).fetchone()
            raise _conflict(name, current[0], version)
        lost: list[str] = []
    else:
        current, old_text, old_head = row
        new_head = old_head if head is None else head.strip()
        # A repeat of the call that wrote this version (no version = the first write, v0).
        if (text, new_head) == (old_text, old_head) and (version or 0) in (current, current - 1):
            return ok(SEP.join(["card already saved", name, f"v{current}"]))
        if version != current:
            raise _conflict(name, current, version)
        args = {"text": text, "head": new_head, "key": key, "version": version}
        saved = await (await conn.execute(UPDATE, args)).fetchone()
        lost = _lost(f"{old_head}\n{old_text}", f"{new_head}\n{text}")
    parts = ["card saved", name, f"v{saved[0]}"]
    if lost:
        parts.append(f"lost refs: {', '.join(lost)}")
    return ok(SEP.join(parts))


def _arg(args: dict[str, Any], key: str, todo: str) -> str:
    value = args.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ToolError("bad_args", f"{key} is missing or blank", todo)
    return value


def _line(row: tuple) -> str:
    """A visible row as text with its ref, for `lost refs`."""
    text, username, tg_id, msg_id = row[2], *row[4:]
    return text if msg_id is None else f"{text} {ref_of(username, tg_id, msg_id)}"


async def _topic(
    conn: AsyncConnection, cid: int | None, name: str, text: str, args: dict[str, Any]
) -> str:
    """Add a summary: `summary saved · <channel> · <topic> · <chars> chars[ · lost refs]`."""
    title = _arg(args, "topic", "Pass the topic title as memory_read shows it")
    if not norm_topic(title):
        raise ToolError("bad_args", "topic has no letters or digits", "Pass the topic title")
    if virtual := virtual_topic(title):
        raise ToolError(
            "bad_args",
            f"{virtual} is never summarized",
            "Summarize a dossier topic; shifts and forecasts are always read whole",
        )
    tz = await local_tz(conn)
    covers_text = _arg(args, "covers_until", "Pass the day of the last entry the summary folds")
    covers: date = parse_local(covers_text, tz, "covers_until").astimezone(tz).date()
    today = datetime.now(tz).date()
    if covers > today:
        raise ToolError(
            "bad_args",
            f"covers_until {covers} is after today",
            "Pass the day of the last entry the summary folds",
        )
    found = await (await conn.execute(TOPIC_ID, (norm_topic(title),))).fetchone()
    rows = []
    if found is not None:
        cur = await conn.execute(TOPIC_ROWS, {"ch": cid or 0, "topic": found[0]})
        rows = [row[1:] for row in await cur.fetchall()]  # without `dossier.id`
    if not rows:
        raise ToolError(
            "bad_args",
            f"{name} has no topic {title.strip()}",
            "Pass a topic from memory_read(index=true)",
        )
    tid, title = found
    # Rows before the active summary's day would come back, uncovered.
    active = next((row for row in rows if row[0] == "summary"), None)
    current = None if active is None else active[3]
    if current is not None and covers < current:
        raise ToolError(
            "bad_args",
            f"covers_until {covers} is before {current} of the current summary",
            f"Pass {current} or later: the new summary replaces the current one",
        )
    kept = [r for r in rows if r[0] == "shift" or (r[0] != "summary" and r[1] > covers)]
    chars = len(text) + sum(len(row[2]) for row in kept)
    limit = await get_state(conn, "topic_max")
    if chars > limit:
        raise ToolError(
            "too_long",
            f"the topic would have {chars} chars, over {limit}",
            "Fold more entries with a later covers_until or shorten the summary",
        )
    saved = "summary saved"
    if active is not None and (active[2], current) == (text, covers):  # a repeat (Hard rule 6)
        saved = "summary already saved"
    else:
        args = {"cid": cid, "tid": tid, "day": today, "text": text, "covers": covers}
        await conn.execute(SUMMARY, args)
    lost = _lost("\n".join(map(_line, rows)), "\n".join([text, *map(_line, kept)]))
    parts = [saved, name, title, f"{spaced(chars)} chars"]
    if lost:
        parts.append(f"lost refs: {', '.join(lost)}")
    return ok(SEP.join(parts))


Handler = Callable[[AsyncConnection, int | None, str, str, dict[str, Any]], Awaitable[str]]
HANDLERS: dict[str, Handler] = {"card": _card, "topic": _topic}


async def rewrite(conn: AsyncConnection, kind: str, channel: str, text: str, **args: Any) -> str:
    """The answer `OK: …`; `args` = the optional arguments given (None = left out)."""
    if kind not in HANDLERS:
        raise ToolError(
            "bad_args", "kind is missing or unknown", f"Pass kind as one of: {', '.join(HANDLERS)}"
        )
    given = {k: v for k, v in args.items() if v is not None}
    if extra := sorted(set(given) - FIELDS[kind]):
        raise ToolError(
            "bad_args",
            f"kind={kind} takes no {', '.join(extra)}",
            f"Pass only: kind, channel, text, {', '.join(sorted(FIELDS[kind]))}",
        )
    if not isinstance(text, str) or not text.strip():
        raise ToolError("bad_args", "text is missing or blank", "Pass the whole new text")
    cid = await resolve_channel(conn, channel)
    name = GLOBAL
    if cid is not None:
        name = (await (await conn.execute(CHANNEL_NAME, (cid,))).fetchone())[0]
    return await HANDLERS[kind](conn, cid, name, text.strip(), given)


@tool_errors
async def memory_rewrite(
    conn: AsyncConnection,
    kind: str,
    channel: str,
    text: str,
    head: str | None = None,
    version: int | None = None,
    topic: str | None = None,
    covers_until: str | None = None,
) -> str:
    """kind=card: replace the card whole from the version memory_read showed. kind=topic: add
    a topic summary of entries up to covers_until (shifts stay). Warns about lost refs."""
    return await rewrite(
        conn,
        kind,
        channel,
        text,
        head=head,
        version=version,
        topic=topic,
        covers_until=covers_until,
    )
