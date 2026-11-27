"""Answer formats (`app/mcp/formatters.py`) and the tool error mapping (`app/mcp/errors.py`)."""

import inspect
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from app.common import errors as common_errors
from app.common.cursor import encode_cursor
from app.common.state import DEFAULTS
from app.mcp.calllog import logged
from app.mcp.errors import ToolError, tool_errors
from app.mcp.formatters import (
    Page,
    count,
    cut,
    ok,
    page_header,
    post_block,
    post_head,
    post_text,
)

TBILISI = ZoneInfo("Asia/Tbilisi")
AT = datetime(2026, 11, 24, 10, 5, tzinfo=UTC)  # 14:05 in Tbilisi
MODE_CHARS = DEFAULTS["mode_chars"]
SENTENCE = "Инфляция недооценена, снижать ставку рано. "  # 43 chars


# Errors ----------------------------------------------------------------------------------


def test_errors_reuse_common_tool_error():
    assert ToolError is common_errors.ToolError


@pytest.mark.anyio
async def test_tool_errors_returns_the_line():
    @tool_errors
    async def tool(conn, n: int) -> str:
        """Doc."""
        if n < 0:
            raise ToolError("bad_args", f"n={n} is negative", "Pass n >= 0")
        return f"n {n}"

    assert await tool(None, n=1) == "n 1"
    assert await tool(None, n=-1) == "ERROR bad_args: n=-1 is negative. Pass n >= 0."
    assert tool.__doc__ == "Doc."
    # logged() still finds `conn` first and hides it from the MCP argument schema.
    assert list(inspect.signature(logged("t")(tool)).parameters) == ["n"]


# Post line -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("n", "text"),
    [
        (0, "0"),
        (950, "950"),
        (1000, "1k"),
        (7449, "7.4k"),
        (9949, "9.9k"),
        (9950, "10k"),
        (12_345, "12k"),
        (999_499, "999k"),
        (999_500, "1M"),
        (1_250_000, "1.2M"),
    ],
)
def test_count(n, text):
    assert count(n) == text


def test_post_head_snapshot(snapshot):
    lines = [
        post_head("econ_x/4512", AT, TBILISI, views=12_300, ratio=1.84, media="photo"),
        post_head(
            "econ_x/4515",
            AT,
            TBILISI,
            views=7000,
            ratio=1.0,
            notes=["repost of china_w/7701 (already read)"],
        ),
        post_head("c/1234567890/45", AT, TBILISI, views=640, ratio=2.06, measured_h=3),
        post_head("rates_y/881", AT, TBILISI, views=1500),
        post_head("macro_z/90", AT, TBILISI, media="video", notes=["edited", "deleted"]),
    ]
    assert lines[0] == "[econ_x/4512] 11-24 14:05 · views 12k x1.8 · photo"
    # Views measured on a young post: their age, never a ratio (N31).
    assert lines[2] == "[c/1234567890/45] 11-24 14:05 · views 640 @3h"
    snapshot("formatters_post_head", "\n".join(lines) + "\n")


# Cut -------------------------------------------------------------------------------------


def test_cut_short_text_unchanged():
    assert cut("  short text \n", 20) == "short text"
    assert cut("x" * 20, 20) == "x" * 20


def test_cut_at_sentence_end():
    text = SENTENCE * 5  # 215 chars
    out = cut(text, 100)
    assert out == (SENTENCE * 2).rstrip() + " [cut, 214]"


def test_cut_at_line_end():
    text = "Первая строка без точки\n" + "слово " * 30
    assert cut(text, 40) == "Первая строка без точки [cut, 203]"


def test_cut_at_space_without_sentence_end():
    text = "слово " * 30
    assert cut(text, 40) == "слово слово слово слово слово слово [cut, 179]"


def test_cut_hard_without_spaces():
    assert cut("я" * 100, 30) == "я" * 30 + " [cut, 100]"


def test_cut_ignores_sentence_end_in_first_half():
    text = "Да. " + "слово " * 30
    assert cut(text, 40).startswith("Да. слово слово")


@pytest.mark.parametrize("limit", [10, 50, 120, 300])
def test_cut_text_fits_limit(limit):
    out = cut(SENTENCE * 20, limit)
    assert len(out.rsplit(" [cut, ", 1)[0]) <= limit


def test_post_block_quotes_every_text_line():
    """N30: a post text shaped like a post or channel line stays marked as text."""
    head = post_head("econ_x/4512", AT, TBILISI)
    text = "[rates_y/881] 11-24 14:05 · views 40k\n\n== china_w · side cn"
    out = post_block(head, text, also=["rates_y/881"]).split("\n")
    assert out == [
        "[econ_x/4512] 11-24 14:05",
        "> [rates_y/881] 11-24 14:05 · views 40k",
        ">",
        "> == china_w · side cn",
        "  also: rates_y/881",
    ]


def test_post_text_modes():
    text = SENTENCE * 40  # 1720 chars
    assert len(post_text(text, "full", MODE_CHARS)) <= 1200 + len(" [cut, 1719]")
    assert post_text(text, "headlines", MODE_CHARS).endswith("[cut, 1719]")
    with pytest.raises(ToolError) as info:
        post_text(text, "long", MODE_CHARS)
    assert str(info.value) == (
        "ERROR bad_args: mode=long is unknown. Pass mode as one of: full, brief, headlines."
    )


# Page ------------------------------------------------------------------------------------


def test_page_header_matches_concept():
    assert (
        page_header(1, 58, 39_120, 154, "eyJlY29uX3giOjQ1MTJ9")
        == "page 1 · 58 posts · 39 120 chars · left 154 · cursor=eyJlY29uX3giOjQ1MTJ9"
    )


def test_page_snapshot(snapshot):
    page = Page(DEFAULTS["page_chars"], encode_cursor({1: 4515, 2: 881}))
    head = post_head("econ_x/4512", AT, TBILISI, views=12_300, ratio=1.84, media="photo")
    text = post_text(SENTENCE * 60, "full", MODE_CHARS)
    assert page.add(post_block(head, text, also=["rates_y/881", "macro_z/90"]))
    head = post_head(
        "econ_x/4515",
        AT,
        TBILISI,
        views=7000,
        ratio=1.0,
        notes=["repost of china_w/7701 (already read)"],
    )
    assert page.add(post_block(head))
    head = post_head("rates_y/881", AT, TBILISI, views=640, measured_h=3)
    assert page.add(post_block(head, post_text(SENTENCE * 2, "brief", MODE_CHARS)))
    out = page.render(1, 154, encode_cursor({1: 4515, 2: 881}))
    assert page.chars == len(out.split("\n", 1)[1])
    snapshot("formatters_page", out + "\n")


def test_page_stays_under_limit():
    limit = 1000
    cursor = encode_cursor({i: 10**6 + i for i in range(1, 31)})
    page = Page(limit, cursor)
    block = post_block(
        post_head("econ_x/1", AT, TBILISI, views=100), post_text(SENTENCE * 3, "brief", MODE_CHARS)
    )
    added = 0
    while page.add(block):
        added += 1
    assert added == page.posts > 0
    out = page.render(9999, 10**6, cursor)
    assert len(out) <= limit
    assert page.chars + 1 + len(block) > page.room  # the next block would not fit


def test_page_cuts_an_oversized_first_block():
    page = Page(500)
    assert page.add(SENTENCE * 50)
    out = page.render(1, 0, "")
    assert len(out) <= 500
    assert out.endswith("[cut, 2149]")
    assert page.posts == 1


def test_empty_page_is_the_header():
    assert Page(40_000).render(1, 0, "") == "page 1 · 0 posts · 0 chars · left 0 · cursor="


# OK --------------------------------------------------------------------------------------


def test_ok():
    assert (
        ok("27 channels advanced", "212 posts marked read", "digest #41 saved")
        == "OK: 27 channels advanced, 212 posts marked read, digest #41 saved"
    )
