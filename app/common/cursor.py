"""The `fetch_new` cursor: base64 (URL-safe, no padding) of compact JSON
{internal channel id: last msg_id given, "p": number of the page it came with}. Opaque to
Claude; passed back unchanged to get the next page or to `mark_read`. The format is a contract:
open chats hold cursors (a cursor without "p" is still accepted).
"""

import base64
import json

from app.common.errors import ToolError

PAGE = "p"  # the key of the page number, next to the channel ids


def encode_cursor(marks: dict[int, int], page: int | None = None) -> str:
    """Cursor of `{channel_id: msg_id}` (+ `page`); keys sorted, so equal marks give equal
    cursors."""
    data: dict[str, int] = {str(k): v for k, v in sorted(marks.items())}
    if page is not None:
        data[PAGE] = page
    raw = json.dumps(data, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def read_cursor(cursor: str | None) -> tuple[dict[int, int], int]:
    """`({channel_id: msg_id}, page)` of a cursor; `({}, 0)` for none. A cursor without a page
    counts as page 1 if it has marks. Raises `ToolError(bad_cursor)`."""
    if not cursor:
        return {}, 0
    s = cursor.strip()
    try:
        data = json.loads(base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)))
        ok = isinstance(data, dict) and all(
            (k == PAGE or k.isascii() and k.isdigit()) and type(v) is int and v >= 0
            for k, v in data.items()
        )
    except ValueError:  # bad base64, UTF-8 or JSON
        ok = False
    if not ok:
        raise ToolError(
            "bad_cursor",
            "the cursor was not issued by this server",
            "Pass the cursor from the last fetch_new page unchanged, or omit it",
        )
    page = data.pop(PAGE, 1 if data else 0)
    return {int(k): v for k, v in data.items()}, page


def decode_cursor(cursor: str | None) -> dict[int, int]:
    """`{channel_id: msg_id}` of a cursor; `{}` for none. Raises `ToolError(bad_cursor)`."""
    return read_cursor(cursor)[0]
