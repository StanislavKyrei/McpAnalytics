"""The page cursor of `fetch_new` and `channel_posts`: base64 (URL-safe, no padding) of compact
JSON {internal channel id: last msg_id given, "p": number of the page it came with, "k": kind
("new" = fetch_new, "chan" = channel_posts)} + the filter of a fetch_new reading: "g": group or
"c": [channel ids, ascending]. Opaque to Claude; passed back unchanged to get the next page or to
`mark_read`. The format is a contract: open chats hold cursors (a cursor without "p" or "k" is
still accepted; without "k" it is of either kind and has no filter).
"""

import base64
import json
from typing import NamedTuple

from app.common.errors import ToolError

PAGE = "p"  # the key of the page number, next to the channel ids
KIND = "k"
GROUP = "g"  # fetch_new filter: a group
CHANNELS = "c"  # fetch_new filter: channel ids
# The kind a tool expects → what a cursor of the other kind gets.
WRONG_KIND = {
    "new": ("the cursor is of channel_posts", "Pass the cursor of the last fetch_new page"),
    "chan": (
        "the cursor is of fetch_new",
        "Pass the cursor of the last channel_posts page of this channel, or omit it",
    ),
}


class Cursor(NamedTuple):
    marks: dict[int, int]  # {channel_id: msg_id}
    page: int
    kind: str | None  # None: issued before P5
    group: str | None
    channels: list[int] | None


def encode_cursor(
    marks: dict[int, int],
    page: int | None = None,
    kind: str | None = None,
    group: str | None = None,
    channels: list[int] | None = None,
) -> str:
    """Cursor of `{channel_id: msg_id}` (+ `page`, `kind`, a fetch_new `group` or `channels`);
    keys sorted, so equal marks give equal cursors."""
    data: dict[str, object] = {str(k): v for k, v in sorted(marks.items())}
    if page is not None:
        data[PAGE] = page
    if kind is not None:
        data[KIND] = kind
    if group is not None:
        data[GROUP] = group
    if channels is not None:
        data[CHANNELS] = sorted(channels)
    raw = json.dumps(data, separators=(",", ":"), ensure_ascii=False)
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def _valid(data: object) -> bool:
    if not isinstance(data, dict) or (GROUP in data and CHANNELS in data):
        return False
    kind = data.get(KIND)
    for k, v in data.items():
        if k == KIND:
            ok = isinstance(v, str) and v in WRONG_KIND
        elif k == GROUP:
            ok = kind == "new" and isinstance(v, str) and bool(v.strip())
        elif k == CHANNELS:
            ok = kind == "new" and isinstance(v, list)
            ok = ok and all(type(i) is int and i >= 0 for i in v)
        else:
            ok = (k == PAGE or k.isascii() and k.isdigit()) and type(v) is int and v >= 0
        if not ok:
            return False
    return True


def read_cursor(cursor: str | None, kind: str | None = None) -> Cursor:
    """The fields of a cursor; `({}, 0, None, None, None)` for none. A cursor without a page
    counts as page 1 if it has marks. `kind` = the kind the caller reads: a cursor of the other
    kind is refused (one without a kind is not). Raises `ToolError(bad_cursor)`."""
    if not cursor:
        return Cursor({}, 0, None, None, None)
    s = cursor.strip()
    try:
        data = json.loads(base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)))
        ok = _valid(data)
    except ValueError:  # bad base64, UTF-8 or JSON
        ok = False
    if not ok:
        raise ToolError(
            "bad_cursor",
            "the cursor was not issued by this server",
            "Pass the cursor from the last fetch_new page unchanged, or omit it",
        )
    got = data.pop(KIND, None)
    if kind is not None and got is not None and got != kind:
        raise ToolError("bad_cursor", *WRONG_KIND[kind])
    group, channels = data.pop(GROUP, None), data.pop(CHANNELS, None)
    page = data.pop(PAGE, 1 if data else 0)
    return Cursor({int(k): v for k, v in data.items()}, page, got, group, channels)


def decode_cursor(cursor: str | None) -> dict[int, int]:
    """`{channel_id: msg_id}` of a cursor; `{}` for none. Raises `ToolError(bad_cursor)`."""
    return read_cursor(cursor).marks
