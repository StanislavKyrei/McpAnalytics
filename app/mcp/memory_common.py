"""Shared memory helpers (concept «Память»): topic names, topic and dossier sizes, forecast score
and the forecasts line of a card head.

A topic is read as its latest active summary (newest not revoked) + the entries and notes dated
after its `covers_until` + every `shift` (never folded into a summary). Its size is the sum of
the text lengths of exactly these rows; a channel's dossier size is the sum over its topics.
"Прогнозы" (from `forecasts`) and "Смена позиций" (the channel's `shift` rows) are virtual
topics: they have no `topics` row and take no `remember` entries.
"""

import re
from dataclasses import dataclass
from datetime import date

from psycopg import AsyncConnection

from app.common.state import get_state
from app.mcp.formatters import SEP

FORECASTS = "Прогнозы"
SHIFTS = "Смена позиций"

_PUNCT = re.compile(r"[\W_]+")


def norm_topic(title: str) -> str:
    """`topics.norm` of a title: lower case, ё→е, punctuation as single spaces, trimmed."""
    return _PUNCT.sub(" ", title.lower().replace("ё", "е")).strip()


VIRTUAL = {norm_topic(FORECASTS): FORECASTS, norm_topic(SHIFTS): SHIFTS}


def virtual_topic(title: str) -> str | None:
    """The canonical name if `title` is a virtual topic, else None."""
    return VIRTUAL.get(norm_topic(title))


SIMILAR = """
SELECT title FROM topics WHERE similarity(norm, %(n)s) >= %(min)s
ORDER BY similarity(norm, %(n)s) DESC, title
"""


async def similar_titles(conn: AsyncConnection, title: str, least: float) -> list[str]:
    """Titles of the stored topics whose norm has trigram similarity ≥ `least`
    (`state.topic_similar`) with the norm of `title`, most similar first (`remember`
    `similar_topic`, `memory_read` `no such topic`)."""
    cur = await conn.execute(SIMILAR, {"n": norm_topic(title), "min": least})
    return [row[0] for row in await cur.fetchall()]


@dataclass(frozen=True)
class TopicSize:
    topic_id: int
    title: str
    chars: int  # text length of the visible rows
    entries: int  # visible rows other than the summary
    last: date | None  # date of the newest visible non-summary row


# Rows of one channel (`_global` = 0) that a topic read shows. Revoked rows are never read.
_SIZES = """
WITH active AS (
  SELECT DISTINCT ON (topic_id) topic_id, id, covers_until
  FROM dossier
  WHERE COALESCE(channel_id, 0) = %(ch)s AND kind = 'summary' AND revoked_at IS NULL
  ORDER BY topic_id, id DESC
)
SELECT t.id, t.title, sum(length(d.text)),
       count(*) FILTER (WHERE d.kind <> 'summary'),
       max(d.date) FILTER (WHERE d.kind <> 'summary')
FROM dossier d
JOIN topics t ON t.id = d.topic_id
LEFT JOIN active a ON a.topic_id = d.topic_id
WHERE COALESCE(d.channel_id, 0) = %(ch)s AND d.revoked_at IS NULL
  AND (%(topic)s::int IS NULL OR d.topic_id = %(topic)s::int)
  AND (d.kind = 'shift' OR d.id = a.id
       OR (d.kind IN ('entry', 'note') AND (a.id IS NULL OR d.date > a.covers_until)))
GROUP BY t.id, t.title
ORDER BY t.title, t.id
"""


async def topic_sizes(
    conn: AsyncConnection, channel_id: int | None, topic_id: int | None = None
) -> list[TopicSize]:
    """Sizes of the topics of a channel (`None` = `_global`) that have visible rows, by title;
    `topic_id` limits it to one topic."""
    cur = await conn.execute(_SIZES, {"ch": channel_id or 0, "topic": topic_id})
    return [TopicSize(*row) for row in await cur.fetchall()]


async def dossier_size(conn: AsyncConnection, channel_id: int | None) -> int:
    """Visible dossier size of a channel (`None` = `_global`): the sum of its topic sizes."""
    return sum(t.chars for t in await topic_sizes(conn, channel_id))


@dataclass(frozen=True)
class Score:
    hit: int  # forecasts that came true
    of: int  # closed as hit or miss (`unclear` is not counted)
    few: bool  # of < state.forecast_min: "мало данных"


async def forecast_scores(conn: AsyncConnection, channel_ids: list[int]) -> dict[int, Score]:
    """«сбылось N из M» for each asked channel (zeros for a channel without closed forecasts)."""
    least = await get_state(conn, "forecast_min")
    cur = await conn.execute(
        "SELECT channel_id, count(*) FILTER (WHERE status = 'hit'),"
        " count(*) FILTER (WHERE status IN ('hit', 'miss'))"
        " FROM forecasts WHERE channel_id = ANY(%s) GROUP BY channel_id",
        (channel_ids,),
    )
    counts = {ch: (hit, of) for ch, hit, of in await cur.fetchall()}
    return {
        ch: Score(hit, of, of < least) for ch in channel_ids for hit, of in [counts.get(ch, (0, 0))]
    }


def score_text(score: Score) -> str:
    """The forecast score «сбылось N из M»: `hit 3 of 7`, `· few data` when M < forecast_min."""
    return f"hit {score.hit} of {score.of}" + (f"{SEP}few data" if score.few else "")


async def forecast_heads(conn: AsyncConnection, channel_ids: list[int]) -> dict[int, str]:
    """The card head line `Open forecasts: N (MM-DD) · hit N of M[ · few data]` of each asked
    channel that has forecasts; `(MM-DD)` = the nearest open deadline, left out with none open."""
    cur = await conn.execute(
        "SELECT channel_id, count(*) FILTER (WHERE status = 'open'),"
        " min(deadline) FILTER (WHERE status = 'open')"
        " FROM forecasts WHERE channel_id = ANY(%s) GROUP BY channel_id",
        (channel_ids,),
    )
    rows = await cur.fetchall()
    scores = await forecast_scores(conn, [row[0] for row in rows])
    return {
        ch: f"Open forecasts: {n}{f' ({nearest:%m-%d})' if nearest else ''}"
        f"{SEP}{score_text(scores[ch])}"
        for ch, n, nearest in rows
    }
