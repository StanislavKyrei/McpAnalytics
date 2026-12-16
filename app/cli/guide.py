"""Quick edit of the rules without a deploy: `python -m app.cli.guide <command>` (`ops/guide.sh`;
concept «Skill and claude.ai project» → «Editing the rules»).

    set     read a guide from stdin and store it in `state.guide`; the tool serves it from
            the next call
    clear   delete `state.guide`: the file `app/mcp/guide.md` is served again
    show    print the served guide (`state.guide` or the file); its source goes to stderr

`set` refuses (`ERROR: …`, exit 1, nothing written) a text whose `## ` sections are not
exactly digest, channel, deep and memory, each once, with nothing but blank lines before
the first.
"""

import argparse
import asyncio
import sys
from collections import Counter
from collections.abc import Callable
from typing import TextIO

from psycopg import AsyncConnection

from app.common.db import connect
from app.common.state import get_state, set_state
from app.mcp.formatters import SEP, spaced
from app.mcp.tools.guide import HEADING, SECTIONS, source, split


class Refused(Exception):
    """A command that cannot run: `ERROR: <what>`, nothing written."""

    def __init__(self, what: str) -> None:
        super().__init__(f"ERROR: {what}")


def check(text: str) -> None:
    """Raise `Refused` unless `text` has exactly the sections of `SECTIONS`, each once."""
    lines = text.splitlines()
    first = next((i for i, line in enumerate(lines) if line.startswith(HEADING)), len(lines))
    if any(line.strip() for line in lines[:first]):
        raise Refused("text before the first '## ' heading. Start the file with '## digest'")
    names = Counter(line[len(HEADING) :].strip() for line in lines if line.startswith(HEADING))
    if set(names) != set(SECTIONS) or max(names.values()) > 1:
        found = ", ".join(f"{n} x{c}" if c > 1 else n for n, c in names.items()) or "none"
        raise Refused(
            f"sections must be {', '.join(SECTIONS)}, each once; found: {found}."
            f" Inside a section use '###' headings only"
        )


async def set_guide(conn: AsyncConnection, text: str) -> list[str]:
    check(text)
    await set_state(conn, "guide", text)
    sizes = SEP.join(f"{name} {spaced(len(body))}" for name, body in split(text).items())
    return [f"OK: state.guide set, served from the next call{SEP}{sizes} chars"]


async def clear(conn: AsyncConnection) -> list[str]:
    cur = await conn.execute("DELETE FROM state WHERE key = 'guide'")
    if not cur.rowcount:
        return ["OK: state.guide was not set, the file app/mcp/guide.md is served"]
    return ["OK: state.guide cleared, the file app/mcp/guide.md is served"]


async def show(conn: AsyncConnection) -> tuple[str, str]:
    """(source, text) of the served guide."""
    stored = await get_state(conn, "guide")
    return ("state.guide" if stored else "file app/mcp/guide.md", await source(conn))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ops/guide.sh", description="Guide override")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("set", "clear", "show"):
        commands.add_parser(name)
    return parser


async def run(
    argv: list[str],
    url: str | None = None,
    out: Callable[[str], None] = print,
    stdin: TextIO | None = None,
    err: Callable[[str], None] = lambda line: print(line, file=sys.stderr),
) -> int:
    """Run one command in one transaction; the process exit code (argparse exits 2 itself)."""
    args = _parser().parse_args(argv)
    text = (stdin or sys.stdin).read() if args.command == "set" else ""
    try:
        async with await connect(url) as conn:  # committed on exit, rolled back on an error
            if args.command == "set":
                lines = await set_guide(conn, text)
            elif args.command == "clear":
                lines = await clear(conn)
            else:
                where, served = await show(conn)
                err(f"source: {where}")
                lines = [served.rstrip("\n")]
    except Refused as e:
        out(str(e))
        return 1
    for line in lines:
        out(line)
    return 0


def main() -> int:
    try:
        return asyncio.run(run(sys.argv[1:]))
    except Exception as e:  # the URL holds the password: class name only
        print(f"ERROR: guide command failed ({type(e).__name__})")
        return 1


if __name__ == "__main__":
    sys.exit(main())
