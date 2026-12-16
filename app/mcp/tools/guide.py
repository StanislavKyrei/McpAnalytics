"""`guide`: the rules for Claude by section (concept «Rules, skill and scenarios»).

Source: `state.guide` if set (`ops/guide.sh set`), else the file `app/mcp/guide.md`. A section
starts with a line `## <name>` and runs to the next one; the answer keeps that line.
`all` gives every section in source order, one after another; sections that do not fit
`state.page_chars` are named in the last line,
`left 2: deep, memory. Call guide(section=...) for each of them`.
"""

from pathlib import Path

from psycopg import AsyncConnection

from app.common.errors import ToolError
from app.common.state import get_page_chars, get_state
from app.mcp.errors import tool_errors
from app.mcp.formatters import Page

FILE = Path(__file__).resolve().parent.parent / "guide.md"
SECTIONS = ("digest", "channel", "deep", "memory")
HEADING = "## "
TAIL = "left {}: {}. Call guide(section=...) for each of them"


def split(text: str) -> dict[str, str]:
    """`{name: section text with its heading line}` in source order; text before the first
    heading is dropped. A repeated name keeps its last section."""
    sections: dict[str, list[str]] = {}
    lines: list[str] | None = None
    for line in text.splitlines():
        if line.startswith(HEADING):
            lines = sections[line[len(HEADING) :].strip()] = [line.rstrip()]
        elif lines is not None:
            lines.append(line)
    return {name: "\n".join(body).strip() for name, body in sections.items()}


async def source(conn: AsyncConnection) -> str:
    """The served guide text: `state.guide` if set, else the file."""
    return await get_state(conn, "guide") or FILE.read_text(encoding="utf-8")


async def render(conn: AsyncConnection, section: str) -> str:
    """The section (or `all`) within `state.page_chars`."""
    if section not in (*SECTIONS, "all"):
        raise ToolError(
            "bad_args",
            f"section={section} is unknown",
            f"Pass section as one of: {', '.join(SECTIONS)}, all",
        )
    sections = split(await source(conn))
    if section != "all":
        if section not in sections:
            raise ToolError(
                "bad_args",
                f"section={section} is missing from the guide",
                'Use guide(section="all") and tell the user to fix the guide (ops/guide.sh)',
            )
        sections = {section: sections[section]}
    limit = await get_page_chars(conn)
    page = Page(limit, TAIL.format(len(sections), ", ".join(sections)))
    names = list(sections)
    shown = 0
    while shown < len(names) and page.add(sections[names[shown]]):
        shown += 1
    rest = names[shown:]
    return "\n".join(page.blocks + ([TAIL.format(len(rest), ", ".join(rest))] if rest else []))


@tool_errors
async def guide(conn: AsyncConnection, section: str = "digest") -> str:
    """Rules for reading the channels: call once at the start of a session and follow them.
    Sections: digest (default), channel, deep, memory, all."""
    return await render(conn, section)
