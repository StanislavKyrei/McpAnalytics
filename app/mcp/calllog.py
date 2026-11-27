"""`logged(tool)`: run a tool on one pooled connection and log the call to `tool_calls`."""

import functools
import inspect
import logging
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from app.common.errors import trace
from app.common.targets import HASH, parse

log = logging.getLogger(__name__)

# Argument keys holding memory or digest texts: never stored in `tool_calls.args`.
TEXT_KEYS = frozenset({"text", "digest", "head", "statement", "note"})
# `channels(target=..., targets=[...])` may hold invite links (secrets): each is stored only
# if it is a username.
HIDDEN = "hidden"
# An invite anywhere in a string argument (`channel`, `channels`, a query, ...): the hash
# (group 1, `targets.HASH`) is a secret and is stored as `<hidden>` (N14). Forms: the links of
# `targets.LINK`, `tg://join?invite=HASH` and the short `+HASH` of `targets.invite_hash` at the
# start or after whitespace with a letter in it (N40: `C++`, `+7 999` stay).
INVITE_RE = re.compile(
    r"(?:(?:https?://)?(?:www\.)?(?:t|telegram)\.me/(?:\+|joinchat/)"
    r"|tg://join\?invite="
    rf"|(?:^|(?<=\s))\+(?=[A-Za-z0-9_-]*[A-Za-z]))({HASH.pattern})",
    re.IGNORECASE,
)
# `tool_calls.ok` is false if any answer line is an error: a whole-call `ERROR` or a batch item's
# `<n>. ERROR` (`remember`, `channels` targets; A14).
ERROR_LINE = re.compile(r"(?m)^(\d+\. )?ERROR")

Tool = Callable[..., Awaitable[str]]


def _username_only(value: Any) -> Any:
    if value is None:
        return None
    try:
        return value if parse(str(value)).username else HIDDEN
    except ValueError:
        return HIDDEN


def _hide_invite(m: re.Match) -> str:
    return m[0][: m.start(1) - m.start()] + "<hidden>"


def _scrub(value: Any) -> Any:
    """Invite hashes hidden in every string, recursively through lists and dicts."""
    if isinstance(value, str):
        return INVITE_RE.sub(_hide_invite, value)
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    if isinstance(value, dict):
        return strip_texts(value)
    return value


def strip_texts(args: dict[str, Any]) -> dict[str, Any]:
    """`args` without `TEXT_KEYS` (also in nested dicts, e.g. `items`); a `target` or an element
    of `targets` that is not a username becomes `hidden`; in every other string an invite hash
    becomes `<hidden>` (`t.me/+<hidden>`)."""
    out = {}
    for key, value in args.items():
        if key in TEXT_KEYS:
            continue
        if key == "target" or (key == "targets" and not isinstance(value, list)):
            value = _username_only(value)
        elif key == "targets":
            value = [_username_only(v) for v in value]
        else:
            value = _scrub(value)
        out[key] = value
    return out


async def _insert(
    conn: AsyncConnection, tool: str, args: dict, ms: int, out_chars: int | None, ok: bool
) -> None:
    await conn.execute(
        "INSERT INTO tool_calls (tool, args, ms, out_chars, ok) VALUES (%s, %s, %s, %s, %s)",
        (tool, Jsonb(strip_texts(args)), ms, out_chars, ok),
    )


def logged(tool: str) -> Callable[[Tool], Tool]:
    """Turn `async def fn(conn, **args) -> str` into the MCP tool `async def (**args) -> str`.

    The wrapper takes a pool connection, runs `fn` in its transaction and adds a `tool_calls`
    row in the same commit; `ok` = no output line matches `ERROR_LINE`. An exception rolls
    the tool back, logs `ok=false`, goes to the server log as `tool <name> failed: ` + `trace`
    (class and frames, never its text: psycopg `DETAIL` holds row values) and is replaced by
    `RuntimeError("<name> failed (<Class>)")` without a cause, which the SDK logs and answers
    `isError` with only "Error executing tool <name>" (N19; `tests/test_mcp_transport.py`
    `test_exception_text_hidden`, `test_db_error_text_hidden`, `test_db_error_not_in_log`).
    """

    def wrap(fn: Tool) -> Tool:
        sig = inspect.signature(fn)

        @functools.wraps(fn)
        async def wrapper(**args: Any) -> str:
            from app.mcp.server import pool  # late: server.py imports the tools

            async with pool().connection() as conn:
                start = time.monotonic()
                try:
                    out = await fn(conn, **args)
                except Exception as e:
                    ms = int((time.monotonic() - start) * 1000)
                    await conn.rollback()
                    await _insert(conn, tool, args, ms, None, False)
                    await conn.commit()
                    log.error("tool %s failed: %s", tool, trace(e))
                    raise RuntimeError(f"{tool} failed ({type(e).__name__})") from None
                ms = int((time.monotonic() - start) * 1000)
                await _insert(conn, tool, args, ms, len(out), not ERROR_LINE.search(out))
            return out

        # MCP builds the argument schema from the signature: hide `conn`.
        wrapper.__signature__ = sig.replace(parameters=list(sig.parameters.values())[1:])
        return wrapper

    return wrap
