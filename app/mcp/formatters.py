"""Text formats of tool answers (concept «MCP-сервер»); pure functions, no DB.

Post block (`fetch_new`, `channel_posts`, `get_posts`; `get_posts` adds the year and forwards):
    [econ_x/4512] 11-24 14:05 · views 12k x1.8 · photo
    > Post text cut to mode_chars[mode] at a sentence end… [cut, 2340]
      also: rates_y/881, macro_z/90
Every text line starts with `> ` (`QUOTE`; an empty one `>`), so a text cannot fake a head,
a channel line or `also:` (N30).
Page: `page 1 · 58 posts · 39 120 chars · left 154 · cursor=...` + the blocks, ≤ `page_chars`.
Write answers: `OK: 27 channels advanced, 212 posts marked read`.
Formats are fixed by `tests/snapshots/formatters_*.txt` and the concept examples.
"""

import re
from collections.abc import Iterable, Sequence
from datetime import datetime
from zoneinfo import ZoneInfo

from app.common.dates import show, show_short
from app.common.errors import ToolError

SEP = " · "
QUOTE = "> "  # starts every line of a post text (N30)
# A sentence ends at . ! ? … (closing quotes/brackets allowed) before whitespace, or at a line end.
SENTENCE_END = re.compile(r"[.!?…]+[\"'»”)\]]*(?=\s)|\n")


def count(n: int) -> str:
    """Compact count: `950`, `7.4k`, `12k`, `1.2M`."""
    if n < 1000:
        return str(n)
    if n < 9950:
        return f"{n / 1000:.1f}".removesuffix(".0") + "k"
    if n < 999_500:
        return f"{round(n / 1000)}k"
    return f"{n / 1_000_000:.1f}".removesuffix(".0") + "M"


def spaced(n: int) -> str:
    """`39 120`: thousands separated by a space."""
    return f"{n:,}".replace(",", " ")


def post_head(
    ref: str,
    date: datetime,
    tz: ZoneInfo,
    *,
    views: int | None = None,
    ratio: float | None = None,
    measured_h: int | None = None,
    forwards: int | None = None,
    media: str | None = None,
    notes: Iterable[str] = (),
    full_date: bool = False,
) -> str:
    """`[econ_x/4512] 11-24 14:05 · views 12k x1.8 · forwards 340 · photo · <notes>`.

    `ratio` = views / channel median (resonance, `x1.8`). `measured_h` = the post's age in
    whole hours when young views were measured: `views 950 @3h` instead of a ratio (N31).
    `full_date` shows the year (`2026-11-24 14:05`). Parts without a value are left out.
    """
    parts = [f"[{ref}] {(show if full_date else show_short)(date, tz)}"]
    if views is not None:
        views_part = f"views {count(views)}"
        if measured_h is not None:
            views_part += f" @{measured_h}h"
        elif ratio is not None:
            views_part += f" x{ratio:.1f}"
        parts.append(views_part)
    if forwards is not None:
        parts.append(f"forwards {count(forwards)}")
    if media:
        parts.append(media)
    parts.extend(notes)
    return SEP.join(parts)


def media_of(kinds: Sequence[str | None]) -> str | None:
    """Media of a post from its parts' `media_kind`s: one part → its kind; an album →
    `album 3 photo/video` (kinds in order, unique; none → `album 3`)."""
    if len(kinds) == 1:
        return kinds[0]
    unique = "/".join(dict.fromkeys(k for k in kinds if k))
    return f"album {len(kinds)}" + (f" {unique}" if unique else "")


def cut(text: str, limit: int) -> str:
    """`text` if it fits `limit`, else its start up to `limit` chars + ` [cut, <full length>]`.

    The start ends at the last sentence end in the second half of the limit, else at the
    last space there, else exactly at `limit`.
    """
    text = text.strip()
    if len(text) <= limit:
        return text
    ends = [m.end() for m in SENTENCE_END.finditer(text, 0, limit + 1) if m.end() <= limit]
    end = ends[-1] if ends and ends[-1] >= limit // 2 else 0
    if not end:
        space = max(text.rfind(" ", 0, limit + 1), text.rfind("\n", 0, limit + 1))
        end = space if space >= limit // 2 else limit
    return f"{text[:end].rstrip()} [cut, {len(text)}]"


def post_text(text: str, mode: str, mode_chars: dict[str, int]) -> str:
    """Post text for `mode` (`full`/`brief`/`headlines`): cut to `mode_chars[mode]`."""
    if mode not in mode_chars:
        raise ToolError(
            "bad_args", f"mode={mode} is unknown", f"Pass mode as one of: {', '.join(mode_chars)}"
        )
    return cut(text, mode_chars[mode])


def quote(text: str) -> str:
    """Every line of a post text with `QUOTE` (an empty one `>`): a text line can never pass
    for a post head, a channel line or `also:` (N30)."""
    return "\n".join(f"{QUOTE}{line}" if line else QUOTE.rstrip() for line in text.split("\n"))


def post_block(head: str, text: str = "", also: Sequence[str] = ()) -> str:
    """Head line, the (already cut) text if any, quoted, and `  also: <refs>` for duplicates."""
    lines = [head]
    if text:
        lines.append(quote(text))
    if also:
        lines.append(f"  also: {', '.join(also)}")
    return "\n".join(lines)


def page_header(number: int, posts: int, chars: int, left: int, cursor: str) -> str:
    """`page 1 · 58 posts · 39 120 chars · left 154 · cursor=...`; `chars` = body length."""
    return (
        SEP.join([f"page {number}", f"{posts} posts", f"{spaced(chars)} chars", f"left {left}"])
        + f"{SEP}cursor={cursor}"
    )


class Page:
    """Blocks of one answer page; header + body stay ≤ `limit` (`state.page_chars`).

    `cursor_bound` is the longest cursor the page may get (e.g. `encode_cursor` of every
    selected channel at its newest msg_id): room for the header is reserved from it.
    """

    def __init__(self, limit: int, cursor_bound: str = "") -> None:
        header_max = page_header(10**4 - 1, limit, limit, 10**9 - 1, cursor_bound)
        self.room = limit - len(header_max) - 1  # 1 = the newline after the header
        self.blocks: list[str] = []
        self.posts = 0
        self.chars = 0

    def add(self, block: str, posts: int = 1) -> bool:
        """Append `block` (counting `posts` posts) if it fits; False = start the next page.

        A block too long for an empty page is cut to fit, so every page takes at least one.
        Keep a channel line and its first post in one block, or the line may end a page.
        """
        sep = 1 if self.blocks else 0
        if self.chars + sep + len(block) > self.room:
            if self.blocks:
                return False
            block = cut(block, self.room - len(f" [cut, {len(block)}]"))
        self.blocks.append(block)
        self.chars += sep + len(block)
        self.posts += posts
        return True

    def render(self, number: int, left: int, cursor: str) -> str:
        """The page text: header line, then the blocks."""
        head = page_header(number, self.posts, self.chars, left, cursor)
        return "\n".join([head, *self.blocks])


def ok(*parts: str) -> str:
    """Write answer: `OK: 27 channels advanced, 212 posts marked read, digest #41 saved`."""
    return "OK: " + ", ".join(parts)
