"""`ToolError`: the one-line tool error `ERROR <code>: <what>. <todo>`.

Lives in `app/common` so the ref, cursor and date helpers can raise it without importing
`app/mcp`; `app/mcp/errors.py` reuses it. Codes: concept «MCP server» -> «General rules».
`trace`: a crash for the log without the exception text (no secrets or foreign data).
"""

import traceback

CODES = frozenset(
    {
        "unknown_channel",
        "unknown_ref",
        "ref_wrong_channel",
        "too_long",
        "version_conflict",
        "similar_topic",
        "topic_full",
        "bad_cursor",
        "bad_args",
        "insufficient_scope",
        "limit",
        "ref_limit",
        "server_error",
    }
)


class ToolError(Exception):
    """`str(error)` is the line the tool returns; `code` is one of `CODES`."""

    def __init__(self, code: str, what: str, todo: str) -> None:
        if code not in CODES:
            raise ValueError(f"Unknown tool error code {code!r}. Add it to the concept and CODES.")
        self.code = code
        super().__init__(f"ERROR {code}: {what.rstrip('.')}. {todo.rstrip('.')}.")


def trace(e: BaseException) -> str:
    """Class name and stack frames of `e`; never its text or its chained causes."""
    return type(e).__name__ + "\n" + "".join(traceback.format_tb(e.__traceback__))
