"""Tunable numbers and service marks in the `state` table (key -> jsonb).

Every key has its default here; a row overrides it. The caller owns the transaction.
"""

from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from app.common.errors import ToolError

# Concept «Database» -> «`state` keys». None = no value until someone writes it.
DEFAULTS: dict[str, Any] = {
    "poll_minutes": 20,
    "history_days": 30,
    "recheck_hours": 6,
    "recheck_days": 3,
    "join_per_day": 15,
    "join_per_pass": 1,
    "resolve_per_pass": 5,
    "join_flood_until": None,
    "flood_wait_max_s": 30,
    "flood_until": None,
    "request_gap_s": 1,
    "flood_extra_s": 5,
    "flood_retries": 2,
    "batch_size": 100,
    "dup_similarity": 0.8,
    "dup_window_days": 7,
    "page_chars": 40000,
    "page_per_channel": 15,
    "mode_chars": {"full": 1200, "brief": 300, "headlines": 120},
    "part_chars": 90000,
    "parts_max": 3,
    "card_max": 4500,
    "head_max": 800,
    "topic_soft": 4500,
    "topic_max": 6000,
    "dossier_channel_max": 100000,
    "topic_similar": 0.6,
    "entry_max": 400,
    "ref_entries_max": 2,
    "dossier_warn": 90000,
    "forecast_min": 5,
    "timezone": "Asia/Tbilisi",
    "last_pass": None,
    "last_recheck_at": None,
    "pass_stale_min": 60,
    "gap_days": 7,
    "backup_pulled_at": None,
    "guide": None,
    "oauth_login_until": None,
    "oauth_login_open_min": 10,
    "oauth_login_open_max_min": 60,
    "oauth_pending_max": 3,
    "oauth_pending_s": 300,
    "oauth_code_s": 60,
    "oauth_access_s": 3600,
    "oauth_refresh_days": 30,
    "refresh_grace_s": 10,
    "oauth_redirect_uris": [
        "https://claude.ai/api/mcp/auth_callback",
        "https://claude.com/api/mcp/auth_callback",
    ],
    "oauth_clients_max": 20,
    "oauth_client_idle_s": 3600,
    "oauth_register_per_min": 10,
    "oauth_events_days": 30,
    "oauth_events_max": 50000,
    "login_ip_per_hour": 10,
    "login_per_hour": 30,
    "login_delay_s": 2,
    "login_delay_max_s": 300,
    "legacy_enabled": True,
    "legacy_until": None,
    "write_limits": {"mark_read": 20, "remember": 30, "memory_rewrite": 60, "channels": 60},
}

# The smallest `page_chars` a page works with (room for the header and a cut block; N34):
# a check of the hand-set value, not a tunable.
PAGE_MIN = 2000


async def get_state(conn: AsyncConnection, key: str) -> Any:
    """The stored value of `key`, or its default if there is no row."""
    cur = await conn.execute("SELECT value FROM state WHERE key = %s", (key,))
    row = await cur.fetchone()
    if row is not None:
        return row[0]
    if key not in DEFAULTS:
        raise KeyError(f"Unknown state key {key!r}. Add it to state.DEFAULTS.")
    return DEFAULTS[key]


async def get_page_chars(conn: AsyncConnection) -> int:
    """`state.page_chars`, read only here; below `PAGE_MIN` → `ToolError(server_error)`."""
    limit = await get_state(conn, "page_chars")
    if limit < PAGE_MIN:
        raise ToolError(
            "server_error",
            f"state.page_chars {limit} is below {PAGE_MIN}",
            "Tell the user to fix it on the server",
        )
    return limit


async def set_state(conn: AsyncConnection, key: str, value: Any) -> None:
    """Insert or replace the value of `key` (any JSON-serializable value)."""
    await conn.execute(
        "INSERT INTO state (key, value) VALUES (%s, %s)"
        " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
        (key, Jsonb(value)),
    )
