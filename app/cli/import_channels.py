"""Channel list import: `python -m app.cli.import_channels < channels.csv` (`ops/` script).

CSV `target,groups,side` (header optional, groups split by `;`, side may be empty). Every row
is checked first; any bad row -> `ERROR line N: ...` lines, nothing written, exit 1. Then in
one transaction: a channel not yet known (by username, case-insensitive, or invite hash) is
added with status `new`; a known one keeps its status and gets a non-empty `side`; groups are
added, never removed. Reruns create no duplicates. Added channels -> `NOTIFY channel_changed`
wakes the collector. Output names channels by username or `#id`, never by invite.
"""

import asyncio
import csv
import sys
from collections.abc import Callable
from typing import TextIO

from app.common.db import connect
from app.common.targets import NOTIFY, Target, add_target, parse

Row = tuple[Target, list[str], str | None]


def read_rows(src: TextIO) -> tuple[list[Row], list[str]]:
    """(rows, error lines); error lines never quote the target (it may be an invite)."""
    rows: list[Row] = []
    errors: list[str] = []
    for n, cells in enumerate(csv.reader(src), start=1):
        cells = [c.strip().lstrip("﻿") for c in cells]
        if not any(cells) or (n == 1 and cells[0].lower() == "target"):
            continue
        if len(cells) > 3:
            errors.append(f"ERROR line {n}: more than 3 columns. Use target,groups,side")
            continue
        target, groups, side = (cells + ["", ""])[:3]
        try:
            parsed = parse(target)
        except ValueError as e:
            errors.append(f"ERROR line {n}: {e}.")
            continue
        names = list(dict.fromkeys(g.strip() for g in groups.split(";") if g.strip()))
        rows.append((parsed, names, side or None))
    return rows, errors


async def run(src: TextIO, url: str | None = None, out: Callable[[str], None] = print) -> int:
    """Import the CSV from `src`; the process exit code."""
    rows, errors = read_rows(src)
    if errors:
        for line in errors:
            out(line)
        out("Nothing imported. Fix the CSV and run again.")
        return 1
    added = existing = 0
    async with await connect(url) as conn:  # one transaction, committed on exit
        for target, groups, side in rows:
            _, name, is_new = await add_target(conn, target, groups, side)
            added += is_new
            existing += not is_new
            out(f"{'added' if is_new else 'exists'} {name}")
        if added:
            await conn.execute(NOTIFY)
    out(f"{added} added, {existing} already known")
    return 0


def main() -> int:
    try:
        return asyncio.run(run(sys.stdin))
    except Exception as e:  # the URL holds the password: class name only
        print(f"ERROR: import failed ({type(e).__name__})")
        return 1


if __name__ == "__main__":
    sys.exit(main())
