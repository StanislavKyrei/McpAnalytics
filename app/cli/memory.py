"""Memory rollback and export: `python -m app.cli.memory <command> …` (`ops/memory.sh`;
concept «Memory» → «Rollback and export»).

    card-history <channel>          versions of a card, newest first (`_global` = common memory)
    card-restore <channel> <v>      make version v current again as a new version; the
                                    replaced one goes to `card_history` by the DB trigger
    summary-revoke <id>             set `revoked_at` of a topic summary: the previous summary
                                    and its entries are read again
    topic-merge "<from>" "<into>"   move every dossier row of a topic into another one
    export <dir>                    visible memory as Markdown, a file per channel

Each command is one transaction; a refused command writes nothing, prints `ERROR …` and exits
1. Topics are matched by `norm_topic`, channels as in the tools (`resolve_channel`).
"""

import argparse
import asyncio
import sys
from collections.abc import Callable
from pathlib import Path
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

from app.common.dates import local_tz, show
from app.common.db import connect
from app.common.errors import ToolError
from app.common.refs import GLOBAL, resolve_channel
from app.common.state import get_state
from app.mcp.formatters import SEP, spaced
from app.mcp.memory_common import (
    Score,
    forecast_heads,
    forecast_scores,
    norm_topic,
    topic_sizes,
    virtual_topic,
)
from app.mcp.tools.memory_read import CARDS, NAMES, _card, _forecasts, _index, _topic


class Refused(Exception):
    """A command that cannot run: `ERROR: <what>`, nothing written."""

    def __init__(self, what: str) -> None:
        super().__init__(f"ERROR: {what}")


# Card key 0 = `_global` (channel_id NULL), as in `cards_channel_uq`.
CARD_NOW = """
SELECT version, updated_at, length(text), length(head) FROM cards
WHERE COALESCE(channel_id, 0) = %s FOR UPDATE
"""
HISTORY = """
SELECT version, replaced_at, length(text), length(head) FROM card_history
WHERE COALESCE(channel_id, 0) = %s ORDER BY replaced_at DESC, version DESC
"""
OLD_CARD = """
SELECT text, head FROM card_history WHERE COALESCE(channel_id, 0) = %s AND version = %s
ORDER BY replaced_at DESC LIMIT 1
"""
# The BEFORE UPDATE trigger `cards_history_trg` keeps the replaced row in `card_history`.
RESTORE = """
UPDATE cards SET text = %s, head = %s, version = version + 1, updated_at = now()
WHERE COALESCE(channel_id, 0) = %s RETURNING version
"""

SUMMARY = """
SELECT d.kind, d.revoked_at, COALESCE(d.channel_id, 0), d.topic_id, t.title
FROM dossier d JOIN topics t ON t.id = d.topic_id WHERE d.id = %s FOR UPDATE OF d
"""

TOPIC = "SELECT id, title FROM topics WHERE norm = %s FOR UPDATE"
# Channels (`_global` = 0) where both topics have rows that are read.
MIXED = """
SELECT COALESCE(channel_id, 0) FROM dossier WHERE topic_id = %(a)s AND revoked_at IS NULL
INTERSECT
SELECT COALESCE(channel_id, 0) FROM dossier WHERE topic_id = %(b)s AND revoked_at IS NULL
"""
REVOKE_MIXED = """
UPDATE dossier SET revoked_at = now()
WHERE topic_id IN (%(a)s, %(b)s) AND kind = 'summary' AND revoked_at IS NULL
  AND COALESCE(channel_id, 0) = ANY(%(mixed)s::bigint[])
RETURNING COALESCE(channel_id, 0)
"""
# A row of the source repeating a target row (same channel, post and text, any kind:
# `dossier_ref_text_uq`) would block the move.
DROP_REPEATS = """
DELETE FROM dossier a USING dossier b
WHERE a.topic_id = %(a)s AND b.topic_id = %(b)s AND a.post_id = b.post_id AND a.text = b.text
  AND COALESCE(a.channel_id, 0) = COALESCE(b.channel_id, 0)
"""

WITH_MEMORY = """
SELECT COALESCE(channel_id, 0) FROM cards
UNION SELECT COALESCE(channel_id, 0) FROM dossier WHERE revoked_at IS NULL
UNION SELECT channel_id FROM forecasts
"""
USERNAMES = "SELECT id, username FROM channels WHERE id = ANY(%s::bigint[])"


async def _names(conn: AsyncConnection, keys: list[int]) -> dict[int, str]:
    """Display names of channel keys (0 = `_global`)."""
    cur = await conn.execute(NAMES, (keys,))
    return dict(await cur.fetchall()) | {0: GLOBAL}


async def _channel(conn: AsyncConnection, text: str) -> tuple[int, str]:
    """(card key, name) of a channel argument; `ToolError(unknown_channel)` if unknown."""
    key = await resolve_channel(conn, text) or 0
    return key, (await _names(conn, [key]))[key]


async def card_history(conn: AsyncConnection, channel: str) -> list[str]:
    """`<name> · card versions, newest first`, the current version, then the replaced ones."""
    key, name = await _channel(conn, channel)
    tz = await local_tz(conn)
    now = await (await conn.execute(CARD_NOW, (key,))).fetchone()
    if now is None:
        raise Refused(f"{name} has no card")
    old = await (await conn.execute(HISTORY, (key,))).fetchall()
    lines = [f"{name}{SEP}card versions, newest first"]
    rows = [(now, "current since")] + [(r, "replaced") for r in old]
    for (version, at, chars, head), when in rows:
        parts = [f"v{version}", f"{when} {show(at, tz)}", f"{spaced(chars)} chars"]
        lines.append(SEP.join([*parts, f"head {spaced(head)} chars"]))
    return lines


async def card_restore(conn: AsyncConnection, channel: str, version: int) -> list[str]:
    """Write version `version` from `card_history` as the next version of the card."""
    key, name = await _channel(conn, channel)
    now = await (await conn.execute(CARD_NOW, (key,))).fetchone()
    if now is None:
        raise Refused(f"{name} has no card")
    current = now[0]
    if version == current:
        return [f"{name} is already at v{current}; nothing changed"]
    old = await (await conn.execute(OLD_CARD, (key, version))).fetchone()
    if old is None:
        raise Refused(f"{name} has no card v{version}. See ops/memory.sh card-history {channel}")
    new = (await (await conn.execute(RESTORE, (*old, key))).fetchone())[0]
    return [f"restored {name} v{version} as v{new}; v{current} is kept in the history"]


async def summary_revoke(conn: AsyncConnection, summary_id: int) -> list[str]:
    """Set `revoked_at` of a summary; its topic is read by the previous summary and entries."""
    row = await (await conn.execute(SUMMARY, (summary_id,))).fetchone()
    if row is None or row[0] != "summary":
        raise Refused(f"no summary #{summary_id}")
    _, revoked_at, key, topic_id, title = row
    name = (await _names(conn, [key]))[key]
    if revoked_at is not None:
        return [f"summary #{summary_id} is already revoked{SEP}{name}{SEP}{title}"]
    await conn.execute("UPDATE dossier SET revoked_at = now() WHERE id = %s", (summary_id,))
    chars = sum(t.chars for t in await topic_sizes(conn, key or None, topic_id))
    return [SEP.join([f"summary #{summary_id} revoked", name, title, f"{spaced(chars)} chars"])]


async def _topic_row(conn: AsyncConnection, title: str) -> tuple[int, str]:
    if virtual := virtual_topic(title):
        raise Refused(f"{virtual} is a virtual topic, it cannot be merged")
    row = await (await conn.execute(TOPIC, (norm_topic(title),))).fetchone()
    if row is None:
        raise Refused(f"no topic {title.strip()}")
    return row


async def topic_merge(conn: AsyncConnection, source: str, target: str) -> list[str]:
    """Move every dossier row of `source` into `target` and delete the `source` topic.

    A source row repeating a target row (same channel, post and text) is dropped. In a channel
    where both topics have rows, their summaries are revoked (each covered only its own topic),
    so the merged topic is read whole until it is summarized again.
    """
    a, a_title = await _topic_row(conn, source)
    b, b_title = await _topic_row(conn, target)
    if a == b:
        raise Refused(f"{source.strip()} and {target.strip()} are the same topic")
    ids = {"a": a, "b": b}
    mixed = [row[0] for row in await (await conn.execute(MIXED, ids)).fetchall()]
    cur = await conn.execute(REVOKE_MIXED, ids | {"mixed": mixed})
    revoked = list(dict.fromkeys(row[0] for row in await cur.fetchall()))
    dropped = (await conn.execute(DROP_REPEATS, ids)).rowcount
    moved = (
        await conn.execute("UPDATE dossier SET topic_id = %s WHERE topic_id = %s", (b, a))
    ).rowcount
    await conn.execute("DELETE FROM topics WHERE id = %s", (a,))
    lines = [
        SEP.join(
            [
                f"merged {a_title} into {b_title}",
                f"{moved} rows moved",
                f"{dropped} repeated rows dropped",
            ]
        )
    ]
    if revoked:
        names = await _names(conn, revoked)
        lines.append(
            f"summaries revoked in: {', '.join(sorted(names[k] for k in revoked))}. "
            f"Summarize {b_title} there again with memory_rewrite"
        )
    return lines


def _file_name(key: int, username: str | None) -> str:
    return f"{GLOBAL}.md" if key == 0 else f"{username or f'channel-{key}'}.md"


async def _markdown(
    conn: AsyncConnection,
    key: int,
    name: str,
    card: tuple | None,
    forecasts: str | None,
    score: Score | None,
    tz: ZoneInfo,
) -> str:
    """What `memory_read(card=full, index=true, topics=<all>, forecasts=all)` shows, unpaged."""
    lines = _card(name, card, "full", forecasts, tz)
    lines += await _index(
        conn, key, await get_state(conn, "topic_soft"), await get_state(conn, "dossier_channel_max")
    )
    blocks = ["\n".join(lines)]
    for t in await topic_sizes(conn, key or None):
        blocks.append(await _topic(conn, key, name, t.title, t.topic_id))
    if forecasts is not None and score is not None:  # a line only for a channel with forecasts
        blocks.append(await _forecasts(conn, key, name, "all", score, tz))
    return "\n\n".join(blocks) + "\n"


async def export(conn: AsyncConnection, directory: Path) -> list[str]:
    """A Markdown file per channel with memory (`_global.md`, `<username>.md`,
    `channel-<id>.md`): card, index, every topic as it is read, all forecasts."""
    keys = [row[0] for row in await (await conn.execute(WITH_MEMORY)).fetchall()]
    names = await _names(conn, keys)
    usernames = dict(await (await conn.execute(USERNAMES, (keys,))).fetchall())
    cards = {row[0]: row[1:] for row in await (await conn.execute(CARDS, (keys,))).fetchall()}
    channels = [k for k in keys if k]
    heads = await forecast_heads(conn, channels)
    scores = await forecast_scores(conn, channels)
    tz = await local_tz(conn)
    directory.mkdir(parents=True, exist_ok=True)
    lines = []
    for key in sorted(keys, key=lambda k: (k != 0, names[k].lower())):
        text = await _markdown(
            conn, key, names[key], cards.get(key), heads.get(key), scores.get(key), tz
        )
        file = _file_name(key, usernames.get(key))
        (directory / file).write_text(text, encoding="utf-8")
        lines.append(f"wrote {file}{SEP}{spaced(len(text))} chars")
    lines.append(f"exported {len(keys)} channels to {directory}")
    return lines


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ops/memory.sh", description="Memory rollback, export")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("card-history").add_argument("channel")
    restore = commands.add_parser("card-restore")
    restore.add_argument("channel")
    restore.add_argument("version", type=int)
    commands.add_parser("summary-revoke").add_argument("id", type=int)
    merge = commands.add_parser("topic-merge")
    merge.add_argument("source")
    merge.add_argument("target")
    commands.add_parser("export").add_argument("dir", type=Path)
    return parser


COMMANDS = {
    "card-history": lambda conn, a: card_history(conn, a.channel),
    "card-restore": lambda conn, a: card_restore(conn, a.channel, a.version),
    "summary-revoke": lambda conn, a: summary_revoke(conn, a.id),
    "topic-merge": lambda conn, a: topic_merge(conn, a.source, a.target),
    "export": lambda conn, a: export(conn, a.dir),
}


async def run(argv: list[str], url: str | None = None, out: Callable[[str], None] = print) -> int:
    """Run one command in one transaction; the process exit code (argparse exits 2 itself)."""
    args = _parser().parse_args(argv)
    try:
        async with await connect(url) as conn:  # committed on exit, rolled back on an error
            lines = await COMMANDS[args.command](conn, args)
    except (Refused, ToolError) as e:
        out(str(e))
        return 1
    for line in lines:
        out(line)
    return 0


def main() -> int:
    try:
        return asyncio.run(run(sys.argv[1:]))
    except Exception as e:  # the URL holds the password: class name only
        print(f"ERROR: memory command failed ({type(e).__name__})")
        return 1


if __name__ == "__main__":
    sys.exit(main())
