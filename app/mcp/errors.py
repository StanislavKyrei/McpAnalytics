"""Tool errors: `ToolError` (defined in `app/common/errors.py`) and its mapping to the answer.

A tool raises `ToolError(code, what, todo)`; `@tool_errors` turns it into the one-line answer
`ERROR <code>: <what>. <todo>.` that `calllog.logged` logs with `ok=false`. Codes: `CODES`.
"""

import functools
from collections.abc import Awaitable, Callable
from typing import Any

from app.common.errors import CODES, ToolError

__all__ = ["CODES", "ToolError", "tool_errors"]


def tool_errors(fn: Callable[..., Awaitable[str]]) -> Callable[..., Awaitable[str]]:
    """Decorate a tool: a raised `ToolError` becomes its answer line.

    Nothing is rolled back: a tool validates its input before it writes. The signature is
    kept (`functools.wraps`), so `logged` still sees `conn` first.
    """

    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> str:
        try:
            return await fn(*args, **kwargs)
        except ToolError as error:
            return str(error)

    return wrapper
