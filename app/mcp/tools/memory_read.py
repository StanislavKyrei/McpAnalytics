"""`memory_read`: the memory of several channels in one call (concept «MCP-сервер» →
«`memory_read`», «Память»).

    # econ_x · v7 · 2026-11-24
    head:
    Экономист, прорыночный, критикует ЦБ.
    Open forecasts: 1 (12-20) · hit 1 of 2 · few data
    card:
    ## Профиль
    …
    index: 2 topics · dossier 4 040/100 000 chars
    - Бюджет · 1 200 chars · 3 entries · last 2026-11-02
    - Ставка ЦБ · 4 840 chars · 7 entries · last 2026-11-24 · needs_compaction
    ## Ставка ЦБ · econ_x · 2 840 chars · 7 entries
    summary #57 (to 2026-10-01): с весны считает инфляцию недооценённой… key: econ_x/3900
    - 2026-11-24 [shift] было: рецессии не будет → стало: риск рецессии есть · econ_x/4512
    ## Прогнозы · econ_x · open 1 of 3 · hit 1 of 2 · few data
    - #14 · 2026-11-02 · due ~2026-12-20 · open · в декабре ставку не снизят · econ_x/4400
    # digest #41 · 2026-11-24 21:05 · scope all · 212 posts
    Digest text.
    left 1 block, next: rates_y. Call memory_read with the same arguments and skip=4

A block per asked channel (in the order asked, a repeat once; `_global` = the memory about
everything): the header `# <name> · v<version> · <local day of the card>` (`· no card` without
one, the name alone for `card=none`), the card head (`card=head`) or head and card text
(`card=full`) — a channel with forecasts gets the server's `Open forecasts: …` line after the
head, even without a card — the dossier index (`index`). After it a block per asked topic (its
visible rows: the latest active summary, the entries after its `covers_until`, every `shift`;
the virtual topics "Смена позиций" = all the channel's shifts, "Прогнозы" = all its
forecasts; a title not in `topics` = `no such topic` with the close titles by
`state.topic_similar`, N37), then the forecasts block for `forecasts=open|all`. Then the last
`digests` digests of reader 1, newest first. The blocks come in this fixed order; `skip` =
blocks already read.
`refs_only` replaces all of that by one block per channel: the posts its dossier rows and
forecasts cite, by topic (`_refs`).
Blocks that do not fit `state.page_chars` are counted in the last line, which names the next
one and the `skip` that reads on from it (N36).
"""

from datetime import datetime
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

from app.common.dates import local_tz, show, show_day
from app.common.refs import GLOBAL, ref_of, resolve_channel
from app.common.state import get_page_chars, get_state
from app.mcp.errors import ToolError, tool_errors
from app.mcp.formatters import SEP, Page, spaced
from app.mcp.memory_common import (
    FORECASTS,
    SHIFTS,
    Score,
    forecast_heads,
    forecast_scores,
    norm_topic,
    score_text,
    similar_titles,
    topic_sizes,
    virtual_topic,
)
from app.mcp.tools.status import NAME, READER

CHANNELS_MAX = 30  # concept «Инструменты»: `channels` (1–30)
CARD_MODES = ("full", "head", "none")
FORECAST_MODES = ("none", "open", "all")
# No digest block is shorter, so a page holds at most `page_chars // MIN_DIGEST` digests.
MIN_DIGEST = len("# digest #1 · 2026-11-24 21:05")
CALL = ". Call memory_read with the same arguments and skip="

NAMES = f"SELECT c.id, {NAME} FROM channels c WHERE c.id = ANY(%s::bigint[])"

# Key 0 = `_global` (channel_id NULL), as in `cards_channel_uq`.
CARDS = """
SELECT COALESCE(channel_id, 0), version, updated_at, head, text FROM cards
WHERE COALESCE(channel_id, 0) = ANY(%s::bigint[])
"""

TOPIC_IDS = "SELECT norm, id, title FROM topics WHERE norm = ANY(%s)"

# The post of a dossier row `d` (any channel's post in `_global`) for its ref.
POST_OF = "LEFT JOIN posts p ON p.id = d.post_id LEFT JOIN channels pc ON pc.id = p.channel_id"

# Visible rows of one topic, the summary first; the rule of `memory_common.topic_sizes`.
TOPIC_ROWS = f"""
WITH active AS (
  SELECT id, covers_until FROM dossier
  WHERE COALESCE(channel_id, 0) = %(ch)s AND topic_id = %(topic)s
    AND kind = 'summary' AND revoked_at IS NULL
  ORDER BY id DESC LIMIT 1
)
SELECT d.id, d.kind, d.date, d.text, d.covers_until, pc.username, pc.tg_id, p.msg_id
FROM dossier d {POST_OF}
WHERE COALESCE(d.channel_id, 0) = %(ch)s AND d.topic_id = %(topic)s AND d.revoked_at IS NULL
  AND (d.kind = 'shift' OR d.id = (SELECT id FROM active)
       OR (d.kind IN ('entry', 'note')
           AND d.date > COALESCE((SELECT covers_until FROM active), '-infinity'::date)))
ORDER BY d.kind <> 'summary', d.date, d.id
"""

SHIFT_ROWS = f"""
SELECT d.date, t.title, d.text, pc.username, pc.tg_id, p.msg_id
FROM dossier d JOIN topics t ON t.id = d.topic_id {POST_OF}
WHERE COALESCE(d.channel_id, 0) = %s AND d.kind = 'shift' AND d.revoked_at IS NULL
ORDER BY d.date, d.id
"""

FORECAST_ROWS = """
SELECT f.id, f.made_at, f.deadline, f.deadline_estimated, f.status, f.statement, f.closed_at,
       f.outcome_note, f.outcome_url, pc.username, pc.tg_id, p.msg_id
FROM forecasts f JOIN posts p ON p.id = f.post_id JOIN channels pc ON pc.id = p.channel_id
WHERE f.channel_id = %s
ORDER BY f.deadline, f.id
"""

# Posts cited by a channel's dossier rows (folded ones too, not revoked) and by its forecasts
# (`%(forecasts)s` = the virtual topic's title, last): a post once per topic, by msg_id.
REFS = """
SELECT false, t.title, pc.username, pc.tg_id, p.msg_id
FROM dossier d JOIN topics t ON t.id = d.topic_id
JOIN posts p ON p.id = d.post_id JOIN channels pc ON pc.id = p.channel_id
WHERE COALESCE(d.channel_id, 0) = %(ch)s AND d.kind IN ('entry', 'shift') AND d.revoked_at IS NULL
UNION
SELECT true, %(forecasts)s, pc.username, pc.tg_id, p.msg_id
FROM forecasts f JOIN posts p ON p.id = f.post_id JOIN channels pc ON pc.id = p.channel_id
WHERE f.channel_id = %(ch)s
ORDER BY 1, 2, 5, 3, 4
"""

DIGESTS = """
SELECT id, created_at, scope, posts_count, text FROM digests
WHERE reader_id = %s ORDER BY id DESC LIMIT %s
"""


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


async def _selected(conn: AsyncConnection, channels: list[str]) -> dict[int, str]:
    """Asked channels as {id (0 = `_global`): display name}, in the order asked, repeats once."""
    if not 1 <= len(channels) <= CHANNELS_MAX:
        raise ToolError(
            "bad_args", f"channels has {len(channels)} items", f"Pass 1 to {CHANNELS_MAX} channels"
        )
    ids = list(dict.fromkeys([await resolve_channel(conn, c) or 0 for c in channels]))
    cur = await conn.execute(NAMES, (ids,))
    names = dict(await cur.fetchall()) | {0: GLOBAL}
    return {cid: names[cid] for cid in ids}


async def _asked_topics(conn: AsyncConnection, topics: list[str]) -> list[tuple[str, int | None]]:
    """Asked topics as (title, topic id), in the order asked, a repeat once. A virtual topic
    gets its canonical name and no id; an unknown title is kept as written, with no id."""
    asked: dict[str, str] = {}
    for title in topics:
        norm = norm_topic(title)
        if not norm:
            raise ToolError("bad_args", "topics has a blank title", "Pass topic titles")
        asked.setdefault(norm, virtual_topic(title) or title.strip())
    cur = await conn.execute(TOPIC_IDS, (list(asked),))
    known = {norm: (title, tid) for norm, tid, title in await cur.fetchall()}
    return [known.get(norm, (title, None)) for norm, title in asked.items()]


def _card(
    name: str, card: tuple | None, mode: str, forecasts: str | None, tz: ZoneInfo
) -> list[str]:
    """The channel header and, by `mode`, the card head with the server's forecasts line
    (`forecast_heads`) and the card text."""
    if mode == "none":
        return [f"# {name}"]
    if card is None:
        return [f"# {name}{SEP}no card", *([forecasts] if forecasts else [])]
    version, updated_at, head, text = card
    lines = [SEP.join([f"# {name}", f"v{version}", show_day(updated_at, tz)])]
    if head.strip():
        lines += ["head:", head.strip()]
    if forecasts:
        lines.append(forecasts)
    if mode == "full" and text.strip():
        lines += ["card:", text.strip()]
    return lines


async def _index(conn: AsyncConnection, cid: int, soft: int, limit: int) -> list[str]:
    """`index: N topics · dossier <chars>/<dossier_channel_max> chars` and a line per topic."""
    topics = await topic_sizes(conn, cid or None)
    total = sum(t.chars for t in topics)
    lines = [
        f"index: {_plural(len(topics), 'topic', 'topics')}"
        f"{SEP}dossier {spaced(total)}/{spaced(limit)} chars"
    ]
    for t in topics:
        parts = [f"- {t.title}", f"{spaced(t.chars)} chars", _plural(t.entries, "entry", "entries")]
        if t.last is not None:
            parts.append(f"last {t.last:%Y-%m-%d}")
        if t.chars > soft:
            parts.append("needs_compaction")
        lines.append(SEP.join(parts))
    return lines


def _ref(username: str | None, tg_id: int | None, msg_id: int | None) -> str:
    return "" if msg_id is None else f"{SEP}{ref_of(username, tg_id, msg_id)}"


def _topic_block(title: str, name: str, chars: int, entries: int, lines: list[str]) -> str:
    """`## <topic> · <channel> · <chars> chars · N entries` and the rows."""
    head = SEP.join(
        [f"## {title}", name, f"{spaced(chars)} chars", _plural(entries, "entry", "entries")]
    )
    return "\n".join([head, *lines])


async def _topic(conn: AsyncConnection, cid: int, name: str, title: str, tid: int) -> str:
    """A dossier topic: `summary #<id> (to <covers_until>): …` (the id for `ops/memory.sh
    summary-revoke`), then `- <date> [shift|note] <text> · <ref>` by date. Size and count as
    in the index."""
    rows = await (await conn.execute(TOPIC_ROWS, {"ch": cid, "topic": tid})).fetchall()
    lines, chars = [], 0
    for did, kind, day, text, covers, username, tg_id, msg_id in rows:
        chars += len(text)
        if kind == "summary":
            lines.append(f"summary #{did} (to {covers:%Y-%m-%d}): {text.strip()}")
        else:
            mark = "" if kind == "entry" else f"[{kind}] "
            lines.append(f"- {day:%Y-%m-%d} {mark}{text.strip()}{_ref(username, tg_id, msg_id)}")
    entries = sum(1 for row in rows if row[1] != "summary")
    return _topic_block(title, name, chars, entries, lines)


def _unknown(title: str, name: str, similar: list[str]) -> str:
    """`## <title> · <channel> · no such topic[; similar: a, b]`: a title not in `topics` (N37)."""
    close = f"; similar: {', '.join(similar)}" if similar else ""
    return SEP.join([f"## {title}", name, f"no such topic{close}"])


async def _shifts(conn: AsyncConnection, cid: int, name: str) -> str:
    """The virtual topic "Смена позиций": every shift of the channel, `[<its topic>]`."""
    rows = await (await conn.execute(SHIFT_ROWS, (cid,))).fetchall()
    lines = [
        f"- {day:%Y-%m-%d} [{title}] {text.strip()}{_ref(username, tg_id, msg_id)}"
        for day, title, text, username, tg_id, msg_id in rows
    ]
    return _topic_block(SHIFTS, name, sum(len(row[2]) for row in rows), len(rows), lines)


def _forecast(row: tuple, tz: ZoneInfo) -> list[str]:
    """`- #<id> · <made> · due [~]<deadline> · <status>[ <closed day>] · <statement> · <ref>`
    and `  outcome: <note> · <url>` for a closed one."""
    fid, made, deadline, estimated, status, statement, closed_at, note, url, *post = row
    if closed_at is not None:
        status += f" {show_day(closed_at, tz)}"
    lines = [
        SEP.join(
            [
                f"- #{fid}",
                f"{made:%Y-%m-%d}",
                f"due {'~' if estimated else ''}{deadline:%Y-%m-%d}",
                status,
                statement.strip(),
            ]
        )
        + _ref(*post)
    ]
    outcome = [part.strip() for part in (note, url) if part and part.strip()]
    if outcome:
        lines.append("  outcome: " + SEP.join(outcome))
    return lines


async def _forecasts(
    conn: AsyncConnection, cid: int, name: str, mode: str, score: Score, tz: ZoneInfo
) -> str:
    """The virtual topic "Прогнозы" from `forecasts`, by deadline: all of them or open only."""
    rows = await (await conn.execute(FORECAST_ROWS, (cid,))).fetchall()
    opened = sum(1 for row in rows if row[4] == "open")
    lines = [
        SEP.join([f"## {FORECASTS}", name, f"open {opened} of {len(rows)}", score_text(score)])
    ]
    for row in rows:
        if mode == "all" or row[4] == "open":
            lines += _forecast(row, tz)
    return "\n".join(lines)


async def _refs(conn: AsyncConnection, cid: int, name: str) -> str:
    """`# <channel> · refs · N refs in M topics`, then `- <topic>: <ref>, …` by title and
    `- Прогнозы: …` last. N counts every ref shown, M every line. A channel's refs are msg_ids
    (all its own posts, Hard rule 5); `_global`'s are full refs."""
    cur = await conn.execute(REFS, {"ch": cid, "forecasts": FORECASTS})
    topics: dict[str, list[str]] = {}
    for _, title, username, tg_id, msg_id in await cur.fetchall():
        ref = str(msg_id) if cid else ref_of(username, tg_id, msg_id)
        topics.setdefault(title, []).append(ref)
    count = _plural(sum(len(refs) for refs in topics.values()), "ref", "refs")
    if topics:
        count += f" in {_plural(len(topics), 'topic', 'topics')}"
    lines = [f"- {title}: {', '.join(refs)}" for title, refs in topics.items()]
    return "\n".join([SEP.join([f"# {name}", "refs", count]), *lines])


def _digest(row: tuple[int, datetime, str | None, int | None, str], tz: ZoneInfo) -> str:
    did, created_at, scope, posts_count, text = row
    parts = [f"# digest #{did}", show(created_at, tz)]
    if scope:
        parts.append(f"scope {scope}")
    if posts_count is not None:
        parts.append(_plural(posts_count, "post", "posts"))
    return "\n".join([SEP.join(parts), *([text.strip()] if text.strip() else [])])


def _left(left: int, name: str, skip: int) -> str:
    """`left N blocks, next: <name>. Call memory_read with the same arguments and skip=<M>`."""
    return f"left {_plural(left, 'block', 'blocks')}, next: {name}{CALL}{skip}"


def _paged(blocks: list[tuple[str, str]], skip: int, limit: int) -> str:
    """Blocks from `skip` on while they fit `limit`, then the `left` line if any remain."""
    if skip >= len(blocks):
        raise ToolError(
            "bad_args",
            f"skip={skip} is past the last of {len(blocks)} blocks",
            "Pass the skip of the last line, or 0",
        )
    names = [name for name, _ in blocks]
    # Room for the `left` line is reserved as if it were the page header's cursor: the line
    # with the longest name and counts no shorter than any real one.
    page = Page(limit, _left(len(names), max(names, key=len), len(names)))
    shown = skip
    while shown < len(blocks) and page.add(blocks[shown][1]):
        shown += 1
    rest = [_left(len(names) - shown, names[shown], shown)] if shown < len(names) else []
    return "\n".join(page.blocks + rest)


def _check(arg: str, value: str, modes: tuple[str, ...]) -> None:
    if value not in modes:
        raise ToolError(
            "bad_args", f"{arg}={value} is unknown", f"Pass {arg} as one of: {', '.join(modes)}"
        )


async def render(
    conn: AsyncConnection,
    channels: list[str],
    card: str = "full",
    index: bool = False,
    topics: list[str] | None = None,
    forecasts: str = "none",
    digests: int = 0,
    skip: int = 0,
    refs_only: bool = False,
) -> str:
    """The answer: channel blocks with their topics and forecasts, then digests (or only the
    refs blocks), from block `skip` on, within `state.page_chars`."""
    _check("card", card, CARD_MODES)
    _check("forecasts", forecasts, FORECAST_MODES)
    if digests < 0:
        raise ToolError("bad_args", f"digests={digests} is negative", "Pass digests 0 or more")
    if skip < 0:
        raise ToolError("bad_args", f"skip={skip} is negative", "Pass skip 0 or more")
    if refs_only:
        passed = {
            "index": index,
            "topics": bool(topics),
            "forecasts": forecasts != "none",
            "digests": digests > 0,
        }
        if any(passed.values()):
            extra = ", ".join(arg for arg, given in passed.items() if given)
            raise ToolError(
                "bad_args",
                f"refs_only=true does not go with {extra}",
                "Call memory_read with refs_only alone, or without it",
            )
    chans = await _selected(conn, channels)
    if refs_only:
        blocks = [(name, await _refs(conn, cid, name)) for cid, name in chans.items()]
        return _paged(blocks, skip, await get_page_chars(conn))
    asked = await _asked_topics(conn, topics or [])
    tz = await local_tz(conn)
    limit = await get_page_chars(conn)
    cards: dict[int, tuple] = {}
    heads: dict[int, str] = {}
    if card != "none":
        cur = await conn.execute(CARDS, (list(chans),))
        cards = {row[0]: row[1:] for row in await cur.fetchall()}
        heads = await forecast_heads(conn, [cid for cid in chans if cid])
    soft = await get_state(conn, "topic_soft")
    dossier_max = await get_state(conn, "dossier_channel_max")
    # "Прогнозы" among the topics = all forecasts at its place; else `forecasts` adds them last.
    if any(title == FORECASTS for title, _ in asked):
        forecasts = "all"
    elif forecasts != "none":
        asked.append((FORECASTS, None))
    scores: dict[int, Score] = {}
    if forecasts != "none":
        scores = await forecast_scores(conn, [cid for cid in chans if cid])
    least = await get_state(conn, "topic_similar")
    similar = {
        title: await similar_titles(conn, title, least)
        for title, tid in asked
        if tid is None and title not in (FORECASTS, SHIFTS)
    }

    blocks: list[tuple[str, str]] = []  # (name for the `left` line, block)
    for cid, name in chans.items():
        lines = _card(name, cards.get(cid), card, heads.get(cid), tz)
        if index:
            lines += await _index(conn, cid, soft, dossier_max)
        blocks.append((name, "\n".join(lines)))
        for title, tid in asked:
            if title == FORECASTS:
                if cid:  # `_global` has no forecasts
                    block = await _forecasts(conn, cid, name, forecasts, scores[cid], tz)
                    blocks.append((f"{name}: {title}", block))
            elif title == SHIFTS:
                blocks.append((f"{name}: {title}", await _shifts(conn, cid, name)))
            elif tid is None:
                blocks.append((f"{name}: {title}", _unknown(title, name, similar[title])))
            else:
                blocks.append((f"{name}: {title}", await _topic(conn, cid, name, title, tid)))
    if digests:
        cur = await conn.execute(DIGESTS, (READER, min(digests, limit // MIN_DIGEST)))
        blocks += [(f"digest #{row[0]}", _digest(row, tz)) for row in await cur.fetchall()]
    return _paged(blocks, skip, limit)


@tool_errors
async def memory_read(
    conn: AsyncConnection,
    channels: list[str],
    card: str = "full",
    index: bool = False,
    topics: list[str] | None = None,
    forecasts: str = "none",
    digests: int = 0,
    skip: int = 0,
    refs_only: bool = False,
) -> str:
    """Memory of 1-30 channels (_global = all): card full/head/none, topic index, topic texts,
    forecasts none/open/all, last N digests; refs_only = cited posts; skip = blocks read."""
    return await render(
        conn,
        channels,
        card=card,
        index=index,
        topics=topics,
        forecasts=forecasts,
        digests=digests,
        skip=skip,
        refs_only=refs_only,
    )
