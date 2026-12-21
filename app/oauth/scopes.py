"""OAuth scopes: which scope each MCP tool (and each `channels` action) needs; `require_scope`.

Scopes are hygiene and a journal, not a security boundary (`docs/architecture/oauth.md`
«Scopes»): claude.ai requests all of them. `offline_access` is never needed by a tool.
"""

from mcp.server.auth.middleware.auth_context import get_access_token

from app.common.errors import ToolError

READ = "tg:read"
WRITE = "tg:write"
DELETE = "tg:delete"
OFFLINE = "offline_access"
TG_SCOPES = (READ, WRITE, DELETE)

# Tool -> scope; `channels` goes by action (`CHANNELS`).
TOOLS = {
    "echo": READ,
    "guide": READ,
    "status": READ,
    "fetch_new": READ,
    "get_posts": READ,
    "channel_posts": READ,
    "search": READ,
    "memory_read": READ,
    "mark_read": WRITE,
    "remember": WRITE,
    "memory_rewrite": WRITE,
}
# `set_groups` may drop groups (`channels.DROP_GROUPS`), so it is a delete.
CHANNELS = {
    "list": READ,
    "add": WRITE,
    "pause": WRITE,
    "resume": WRITE,
    "set_side": WRITE,
    "archive": DELETE,
    "set_groups": DELETE,
}


def needed(tool: str, action: str | None = None) -> str:
    """The scope `tool` (with `action` for `channels`) needs; KeyError for an unknown one."""
    if tool == "channels":
        return CHANNELS[action]
    return TOOLS[tool]


def require_scope(tool: str, action: str | None = None) -> None:
    """`ToolError(insufficient_scope)` if the caller's token lacks the scope `needed(tool,
    action)`; no token (the in-memory `Client(mcp)`) = allowed. The token is the SDK's
    `get_access_token()` (set by its auth middleware); legacy has all `TG_SCOPES`."""
    token = get_access_token()
    if token is None:
        return
    scope = needed(tool, action)
    if scope not in token.scopes:
        name = f"{tool} {action}" if action else tool
        raise ToolError(
            "insufficient_scope",
            f"{name} needs {scope}",
            f"Tell the user to reconnect tg-reader and allow {scope}",
        )
