"""`remember`: write a batch of 1-50 memory items (concept «MCP server» → «`remember`»,
«Memory» → «What to write»).

    1. OK: entry saved · econ_x · Ставка ЦБ · 2 840 chars
    2. OK: shift saved · econ_x · Инфляция · new topic · 61 chars
    3. OK: entry already saved · econ_x · Ставка ЦБ · 4 620 chars · needs_compaction
    4. OK: note saved · _global · Интересы · 80 chars · dossier_near_limit 90 080/100 000
    5. OK: forecast saved · econ_x · #14 · due ~2026-12-20
    6. OK: outcome saved · econ_x · #9 · hit · hit 3 of 7
    7. ERROR ref_wrong_channel: rates_y/881 is a post of rates_y, not of econ_x. Write …
    8. ERROR ref_limit: econ_x/4512 already has 2 rows in Ставка ЦБ of econ_x. Add …

A line per item, in the order given; each item is checked and written alone in its own savepoint,
so an error in one leaves the others; a DB error of one item → `N. ERROR server_error: … (<Class>)`
(N39). Every check of an item runs before its writes (a new topic row too).
`entry` / `shift` (`channel`, `topic`, `text`, `ref`, `new_topic`?) go into a dossier topic,
dated by the local day of the post; the ref must be a stored post of that channel (`_global`:
of any channel). `note` (`topic`, `text`, `new_topic`?, `channel` only `_global`) = the reader's
own words in `_global`, dated today. A repeat (channel + topic + ref + text, any type; a note:
topic + text) writes nothing; at most `state.ref_entries_max` rows of a channel topic cite one
post, another one → `ref_limit`. `forecast` (`channel`, `statement`, `deadline`,
`deadline_estimated`?, `ref`) = the channel author's checkable statement, made on the local day
of its post (a repeat = the same post and statement). `outcome` (`forecast_id`, `status`,
`note`, `source_url`?) closes an open forecast; the same outcome again writes nothing, another
one is refused.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Annotated, Any
from zoneinfo import ZoneInfo

import psycopg
from psycopg import AsyncConnection
from pydantic import Field

from app.common.dates import local_tz, parse_local
from app.common.refs import GLOBAL, ref_of, resolve_channel, resolve_ref
from app.common.state import get_page_chars, get_state
from app.mcp.errors import ToolError, tool_errors
from app.mcp.formatters import SEP, cut, ok, spaced
from app.mcp.memory_common import (
    dossier_size,
    forecast_scores,
    norm_topic,
    score_text,
    similar_titles,
    topic_sizes,
    virtual_topic,
)
from app.mcp.tools.status import NAME

ITEMS_MAX = 50  # concept «Tools»: `items` (1–50)
DOSSIER_FIELDS = {"channel", "topic", "text", "ref", "new_topic"}
# Allowed keys per item type (besides `type`).
FIELDS = {
    "entry": DOSSIER_FIELDS,
    "shift": DOSSIER_FIELDS,
    "note": {"channel", "topic", "text", "new_topic"},
    "forecast": {"channel", "statement", "deadline", "deadline_estimated", "ref"},
    "outcome": {"forecast_id", "status", "note", "source_url"},
}
# The `items` schema text for `tools/list` (A13): the SDK sees plain dicts, so one bad item
# is refused by `_item` alone and never fails the whole call.
ITEMS_DESCRIPTION = (
    f"1-{ITEMS_MAX} dicts: type and its fields. "
    + "; ".join(f"{kind}: {', '.join(sorted(keys))}" for kind, keys in FIELDS.items())
    + ". Optional: new_topic, deadline_estimated, source_url; note channel only _global."
)
STATEMENT_MAX = 400  # the CHECK on `forecasts.statement` (concept «Database»)
OUTCOMES = ("hit", "miss", "unclear")

CHANNEL_NAME = f"SELECT {NAME} FROM channels c WHERE c.id = %s"

# The channel of a resolved ref and its post, if stored.
POST = f"""
SELECT c.username, c.tg_id, {NAME}, p.id, p.date
FROM channels c LEFT JOIN posts p ON p.channel_id = c.id AND p.msg_id = %s
WHERE c.id = %s
"""

# A repeat: the same channel, topic, post and text, any kind (`dossier_ref_text_uq`); a note: the
# same topic and text (`dossier_note_uq`).
EXISTS = """
SELECT EXISTS (
  SELECT 1 FROM dossier
  WHERE COALESCE(channel_id, 0) = %(ch)s AND topic_id = %(topic)s AND text = %(text)s
    AND (post_id = %(post)s OR (%(post)s::bigint IS NULL AND post_id IS NULL AND kind = 'note'))
)
"""

# Serializes entries and shifts of one topic (as `memory_rewrite.TOPIC_ID`): a parallel call
# waits for the commit, then counts its rows (N3).
TOPIC_LOCK = "SELECT 1 FROM topics WHERE id = %s FOR UPDATE"
# Rows of any kind citing one post in a channel topic (`ref_limit`).
REF_ROWS = """
SELECT count(*) FROM dossier
WHERE COALESCE(channel_id, 0) = %s AND topic_id = %s AND post_id = %s
"""

# No conflict target: `dossier_ref_text_uq` and `dossier_note_uq` are both arbiters, so a
# parallel same entry, shift or note waits for the other call and inserts nothing (N3).
INSERT = """
INSERT INTO dossier (channel_id, topic_id, kind, date, text, post_id)
VALUES (%(cid)s, %(topic)s, %(kind)s, %(day)s, %(text)s, %(post)s)
ON CONFLICT DO NOTHING RETURNING id
"""

# A repeat (`forecasts_post_statement_uq`) inserts nothing; the stored row is read then.
FORECAST = """
INSERT INTO forecasts (channel_id, post_id, made_at, deadline, deadline_estimated, statement)
VALUES (%s, %s, %s, %s, %s, %s)
ON CONFLICT DO NOTHING RETURNING id, deadline, deadline_estimated
"""
FORECAST_OF = (
    "SELECT id, deadline, deadline_estimated FROM forecasts WHERE post_id = %s AND statement = %s"
)

CLOSE = """
UPDATE forecasts
SET status = %(status)s, outcome_note = %(note)s, outcome_url = %(url)s, closed_at = %(now)s
WHERE id = %(id)s
"""


@dataclass(frozen=True)
class Limits:
    tz: ZoneInfo
    now: datetime  # UTC: `closed_at` of an outcome
    today: date  # local day: the date of a note
    entry_max: int
    ref_max: int  # dossier rows citing one post in a channel topic
    similar: float
    soft: int
    top: int
    warn: int
    dossier_max: int


async def _limits(conn: AsyncConnection, now: datetime) -> Limits:
    tz = await local_tz(conn)
    keys = ("entry_max", "ref_entries_max", "topic_similar", "topic_soft", "topic_max")
    values = [await get_state(conn, key) for key in (*keys, "dossier_warn", "dossier_channel_max")]
    return Limits(tz, now, now.astimezone(tz).date(), *values)


def _text(item: dict[str, Any], key: str) -> str:
    """A required non-blank string field, stripped."""
    value = item.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ToolError("bad_args", f"{key} is missing or blank", f"Pass {key} as a string")
    return value.strip()


async def _channel_name(conn: AsyncConnection, cid: int | None) -> str:
    if cid is None:
        return GLOBAL
    return (await (await conn.execute(CHANNEL_NAME, (cid,))).fetchone())[0]


async def _post(
    conn: AsyncConnection, ref: str, cid: int | None, name: str, tz: ZoneInfo
) -> tuple[int, date, str]:
    """Id, local day and canonical ref of the stored post `ref`; in a channel it must be that
    channel's post."""
    ch, msg_id = await resolve_ref(conn, ref)
    username, tg_id, owner, post_id, at = await (await conn.execute(POST, (msg_id, ch))).fetchone()
    shown = ref_of(username, tg_id, msg_id)
    if post_id is None:
        raise ToolError(
            "unknown_ref",
            f"{shown} is not in the archive",
            "Pass refs exactly as tools show them, or find posts with search()",
        )
    if cid is not None and ch != cid:
        raise ToolError(
            "ref_wrong_channel",
            f"{shown} is a post of {owner}, not of {name}",
            "Write to a channel's memory only its author's words, with a ref to its own post",
        )
    return post_id, at.astimezone(tz).date(), shown


async def _topic(
    conn: AsyncConnection, title: str, new: bool, similar: float
) -> tuple[int | None, str]:
    """(id, title) of the topic `title` (matched by `norm_topic`); id None = a new topic, to be
    created after the other checks. A new title close to existing ones needs `new`."""
    norm = norm_topic(title)
    if not norm:
        raise ToolError("bad_args", "topic has no letters or digits", "Pass a topic title")
    if virtual := virtual_topic(title):
        raise ToolError(
            "bad_args",
            f"{virtual} is built by the server",
            "Write a position shift as type=shift into its own topic, forecasts as type=forecast",
        )
    cur = await conn.execute("SELECT id, title FROM topics WHERE norm = %s", (norm,))
    if row := await cur.fetchone():
        return row[0], row[1]
    if not new:
        if close := await similar_titles(conn, title, similar):
            raise ToolError(
                "similar_topic",
                f'no topic "{title}", similar: {", ".join(close)}',
                "Use one of these titles, or pass new_topic: true to start a new topic",
            )
    return None, title


async def _create_topic(conn: AsyncConnection, title: str) -> int:
    norm = norm_topic(title)
    cur = await conn.execute(
        "INSERT INTO topics (title, norm) VALUES (%s, %s) ON CONFLICT (norm) DO NOTHING"
        " RETURNING id",
        (title, norm),
    )
    row = await cur.fetchone()
    if row is None:  # created meanwhile by a parallel call
        cur = await conn.execute("SELECT id FROM topics WHERE norm = %s", (norm,))
        row = await cur.fetchone()
    return row[0]


async def _topic_chars(conn: AsyncConnection, cid: int | None, tid: int) -> int:
    sizes = await topic_sizes(conn, cid, tid)
    return sizes[0].chars if sizes else 0


async def _ref_rows(conn: AsyncConnection, cid: int | None, tid: int, post_id: int) -> int:
    return (await (await conn.execute(REF_ROWS, (cid or 0, tid, post_id))).fetchone())[0]


async def _dossier(conn: AsyncConnection, kind: str, item: dict[str, Any], lim: Limits) -> str:
    """An `entry`, `shift` or `note` row; the answer after `OK: `."""
    if kind == "note":
        cid = await resolve_channel(conn, _text(item, "channel") if "channel" in item else GLOBAL)
        if cid is not None:
            raise ToolError(
                "bad_args",
                "a note goes only to _global",
                "Write the channel author's words as type=entry with a ref",
            )
    else:
        cid = await resolve_channel(conn, _text(item, "channel"))
    name = await _channel_name(conn, cid)
    post_id, day, ref = None, lim.today, None
    if kind != "note":
        post_id, day, ref = await _post(conn, _text(item, "ref"), cid, name, lim.tz)
    text = _text(item, "text")
    if len(text) > lim.entry_max:
        raise ToolError(
            "too_long",
            f"text has {len(text)} chars, over {lim.entry_max}",
            "Write one shorter line in your own words",
        )
    new = item.get("new_topic", False)
    if not isinstance(new, bool):
        raise ToolError("bad_args", "new_topic is not true or false", "Pass new_topic: true")
    tid, title = await _topic(conn, _text(item, "topic"), new, lim.similar)

    fresh = True  # False = a repeat: nothing is written
    if tid is not None:
        if post_id is not None:
            await conn.execute(TOPIC_LOCK, (tid,))
        args = {"ch": cid or 0, "topic": tid, "post": post_id, "text": text}
        if (await (await conn.execute(EXISTS, args)).fetchone())[0]:
            fresh = False
        elif post_id is not None and await _ref_rows(conn, cid, tid, post_id) >= lim.ref_max:
            raise ToolError(
                "ref_limit",
                f"{ref} already has {lim.ref_max} rows in {title} of {name}",
                "Add the new point to one of them via a topic summary"
                " (memory_rewrite kind=topic), or cite another post",
            )
        elif (chars := await _topic_chars(conn, cid, tid)) > lim.top:
            raise ToolError(
                "topic_full",
                f"{title} of {name} has {spaced(chars)} chars, over {spaced(lim.top)}",
                "Compact it with memory_rewrite(kind=topic), then repeat this item",
            )
    parts = [name, title]
    if tid is None:
        tid = await _create_topic(conn, title)
        parts.append("new topic")
    if fresh:
        args = {"cid": cid, "topic": tid, "kind": kind, "day": day, "text": text, "post": post_id}
        # No row back = the same item written meanwhile by a parallel call.
        fresh = (await (await conn.execute(INSERT, args)).fetchone()) is not None
    parts.insert(0, f"{kind} saved" if fresh else f"{kind} already saved")

    chars = await _topic_chars(conn, cid, tid)
    parts.append(f"{spaced(chars)} chars")
    if chars > lim.soft:
        parts.append("needs_compaction")
    if (total := await dossier_size(conn, cid)) > lim.warn:
        parts.append(f"dossier_near_limit {spaced(total)}/{spaced(lim.dossier_max)}")
    return SEP.join(parts)


async def _forecast(conn: AsyncConnection, kind: str, item: dict[str, Any], lim: Limits) -> str:
    """A `forecasts` row: `forecast saved · <channel> · #<id> · due [~]<deadline>`."""
    cid = await resolve_channel(conn, _text(item, "channel"))
    if cid is None:
        raise ToolError(
            "bad_args", "_global has no forecasts", "Write a forecast to its author's channel"
        )
    name = await _channel_name(conn, cid)
    post_id, made, _ = await _post(conn, _text(item, "ref"), cid, name, lim.tz)
    statement = _text(item, "statement")
    if len(statement) > STATEMENT_MAX:
        raise ToolError(
            "too_long",
            f"statement has {len(statement)} chars, over {STATEMENT_MAX}",
            "Write one shorter checkable statement",
        )
    deadline = parse_local(_text(item, "deadline"), lim.tz, "deadline").astimezone(lim.tz).date()
    if deadline < made:
        raise ToolError(
            "bad_args",
            f"deadline {deadline} is before the post's day {made}",
            "Pass the day by which the statement should come true",
        )
    estimated = item.get("deadline_estimated", False)
    if not isinstance(estimated, bool):
        raise ToolError(
            "bad_args",
            "deadline_estimated is not true or false",
            "Pass deadline_estimated: true when the author named no exact date",
        )
    args = (cid, post_id, made, deadline, estimated, statement)
    saved, row = "forecast saved", await (await conn.execute(FORECAST, args)).fetchone()
    if row is None:  # the same post and statement: stored before
        saved = "forecast already saved"
        row = await (await conn.execute(FORECAST_OF, (post_id, statement))).fetchone()
    fid, due, est = row
    return SEP.join([saved, name, f"#{fid}", f"due {'~' if est else ''}{due:%Y-%m-%d}"])


async def _outcome(conn: AsyncConnection, kind: str, item: dict[str, Any], lim: Limits) -> str:
    """Closes an open forecast: `outcome saved · <channel> · #<id> · <status> · <score>`."""
    fid = item.get("forecast_id")
    if isinstance(fid, bool) or not isinstance(fid, int):
        raise ToolError(
            "bad_args",
            "forecast_id is not a number",
            "Pass the #id shown by status() or memory_read(forecasts=open)",
        )
    status = item.get("status")
    if status not in OUTCOMES:
        raise ToolError(
            "bad_args",
            "status is missing or unknown",
            f"Pass status as one of: {', '.join(OUTCOMES)}",
        )
    note = _text(item, "note")
    url = _text(item, "source_url") if "source_url" in item else None
    for key, value in (("note", note), ("source_url", url)):
        if value is not None and len(value) > lim.entry_max:
            raise ToolError(
                "too_long",
                f"{key} has {len(value)} chars, over {lim.entry_max}",
                "Write one shorter line",
            )
    cur = await conn.execute(
        "SELECT channel_id, status FROM forecasts WHERE id = %s FOR UPDATE", (fid,)
    )
    if (row := await cur.fetchone()) is None:
        raise ToolError(
            "bad_args",
            f"no forecast #{fid}",
            "Pass the #id shown by status() or memory_read(forecasts=open)",
        )
    cid, current = row
    if current == "open":
        args = {"status": status, "note": note, "url": url, "now": lim.now, "id": fid}
        await conn.execute(CLOSE, args)
        saved = "outcome saved"
    elif current == status:
        saved = "outcome already saved"
    else:
        raise ToolError(
            "bad_args",
            f"forecast #{fid} is already closed as {current}",
            "An outcome is final; see it with memory_read(forecasts=all)",
        )
    score = (await forecast_scores(conn, [cid]))[cid]
    return SEP.join([saved, await _channel_name(conn, cid), f"#{fid}", status, score_text(score)])


Handler = Callable[[AsyncConnection, str, dict[str, Any], Limits], Awaitable[str]]
HANDLERS: dict[str, Handler] = {
    "entry": _dossier,
    "shift": _dossier,
    "note": _dossier,
    "forecast": _forecast,
    "outcome": _outcome,
}


async def _item(conn: AsyncConnection, item: dict[str, Any], lim: Limits) -> str:
    kind = item.get("type")
    if not isinstance(kind, str) or kind not in HANDLERS:
        raise ToolError(
            "bad_args", "type is missing or unknown", f"Pass type as one of: {', '.join(FIELDS)}"
        )
    if extra := sorted(set(item) - FIELDS[kind] - {"type"}):
        raise ToolError(
            "bad_args",
            f"{kind} takes no {', '.join(extra)}",
            f"Pass only: type, {', '.join(sorted(FIELDS[kind]))}",
        )
    return ok(await HANDLERS[kind](conn, kind, item, lim))


async def save(conn: AsyncConnection, items: list[dict[str, Any]], now: datetime) -> str:
    """The answer: a numbered line per item, `OK: …` or `ERROR <code>: …`, ≤ `page_chars`."""
    if not 1 <= len(items) <= ITEMS_MAX:
        raise ToolError(
            "bad_args", f"items has {len(items)} entries", f"Pass 1 to {ITEMS_MAX} items"
        )
    limit = await get_page_chars(conn)  # a bad value fails before any write
    lim = await _limits(conn, now)
    lines = []
    for n, item in enumerate(items, 1):
        try:
            # A savepoint (the reads above opened the transaction): a failed item leaves nothing.
            async with conn.transaction():
                line = await _item(conn, item, lim)
        except ToolError as error:
            line = str(error)
        except psycopg.Error as error:  # N39: only this item is lost; class name only
            line = str(
                ToolError(
                    "server_error",
                    f"item failed on the server ({type(error).__name__})",
                    "Retry it once",
                )
            )
        lines.append(f"{n}. {line}")
    out = "\n".join(lines)
    # Only echoed topic titles could make it long; cut so that ` [cut, N]` fits too.
    return out if len(out) <= limit else cut(out, limit - len(f" [cut, {len(out)}]"))


@tool_errors
async def remember(
    conn: AsyncConnection,
    items: Annotated[list[dict[str, Any]], Field(description=ITEMS_DESCRIPTION)],
) -> str:
    """Save 1-50 memory items, a line each: entry/shift/forecast = the channel author's words
    with a ref to its post; note = the user's words (_global); outcome closes a forecast."""
    return await save(conn, items, datetime.now(UTC))
