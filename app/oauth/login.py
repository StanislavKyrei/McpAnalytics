"""Login check (`docs/architecture/oauth.md` «Login», «Password, TOTP»): POST `/login` limits in
`login_attempts`, then the `users` password and TOTP.

The SQL of `users` and `login_attempts` lives here (oauth.md «Package layout»), not in
`store.py`. Times are the DB `now()`. The caller owns the transaction. Nothing here logs.
"""

import ipaddress
from typing import Any

from cryptography.fernet import InvalidToken
from psycopg import AsyncConnection

from app.common.state import get_state
from app.oauth import secret

GLOBAL = "global"
# Exponent cap of the delay: 2^30 · `login_delay_s` is far beyond any `login_delay_max_s`.
DELAY_EXP_MAX = 30

# A row whose hour window is over and whose delay has passed is the same as no row.
CLEAN = """
    DELETE FROM login_attempts
    WHERE window_start <= now() - interval '1 hour' AND (next_at IS NULL OR next_at <= now())
"""
ADD_KEYS = "INSERT INTO login_attempts (key) SELECT unnest(%s::text[]) ON CONFLICT (key) DO NOTHING"
LOCK_KEYS = """
    SELECT key, count, coalesce(next_at > now(), false) FROM login_attempts
    WHERE key = ANY(%s) ORDER BY key FOR UPDATE
"""
# Every admitted attempt counts as a failure until `check_login` succeeds.
COUNT = f"""
    UPDATE login_attempts SET count = count + 1, fails = fails + 1,
      next_at = now() + make_interval(
        secs => least(%(delay)s * power(2, least(fails, {DELAY_EXP_MAX})), %(max)s))
    WHERE key = ANY(%(keys)s)
"""
RESET = "UPDATE login_attempts SET fails = 0, next_at = NULL WHERE key = ANY(%s)"
GET_USER = "SELECT id, reader_id, password_hash, totp_secret FROM users WHERE login = %s"
USE_STEP = """
    UPDATE users SET last_totp_step = %(step)s
    WHERE id = %(id)s AND last_totp_step < %(step)s RETURNING reader_id
"""


def ip_key(ip: str | None) -> str:
    """The `login_attempts` key of a client IP: IPv4 as is, IPv6 as its `/64` (an IPv4-mapped
    IPv6 as the IPv4); not an IP → `unknown`."""
    try:
        addr = ipaddress.ip_address(ip or "")
    except ValueError:
        return "unknown"
    if addr.version == 6:
        if addr.ipv4_mapped is not None:
            return str(addr.ipv4_mapped)
        return str(ipaddress.ip_network(f"{addr}/64", strict=False))
    return str(addr)


def _keys(ip: str | None) -> list[str]:
    return [ip_key(ip), GLOBAL]


async def count_attempt(conn: AsyncConnection, ip: str | None) -> bool:
    """Admit one POST `/login` attempt (before any scrypt): False = refused, nothing counted —
    a key's delay (`next_at`) is running or its hour window is full (`login_ip_per_hour` for
    the IP key, `login_per_hour` for `global`). Admitted: both keys count it and, as a failure
    until `check_login` succeeds, get `next_at` = now + `login_delay_s`·2^(fails−1) ≤
    `login_delay_max_s`. Expired rows are deleted first."""
    keys = _keys(ip)
    ceilings = {
        keys[0]: await get_state(conn, "login_ip_per_hour"),
        GLOBAL: await get_state(conn, "login_per_hour"),
    }
    await conn.execute(CLEAN)
    await conn.execute(ADD_KEYS, (keys,))
    rows = await (await conn.execute(LOCK_KEYS, (keys,))).fetchall()
    if any(waiting or count >= ceilings[key] for key, count, waiting in rows):
        return False
    delay = await get_state(conn, "login_delay_s")
    limit = await get_state(conn, "login_delay_max_s")
    await conn.execute(COUNT, {"delay": delay, "max": limit, "keys": keys})
    return True


async def _user(conn: AsyncConnection, login: str) -> dict[str, Any] | None:
    row = await (await conn.execute(GET_USER, (login,))).fetchone()
    if row is None:
        return None
    return dict(zip(("id", "reader_id", "password_hash", "totp_secret"), row, strict=True))


async def check_login(
    conn: AsyncConnection, login: str, password: str, code: str, ip: str | None
) -> str | None:
    """The subject (`str(readers.id)`) if `password` (scrypt; an unknown login checks the dummy
    hash) and the TOTP `code` are right and the code's step is newer than
    `users.last_totp_step` (atomic update: a replayed code fails). Success resets `fails` and
    `next_at` of both keys of `ip`. Any failure → None, same answer. Call after
    `count_attempt` admitted the attempt."""
    user = await _user(conn, login)
    if not await secret.check_password(password, user and user["password_hash"]):
        return None
    try:
        totp = secret.decrypt(user["totp_secret"])
    except InvalidToken:  # another OAUTH_KEY: `user-reset` needed
        return None
    step = secret.check_totp(totp, code)
    if step is None:
        return None
    row = await (await conn.execute(USE_STEP, {"step": step, "id": user["id"]})).fetchone()
    if row is None:
        return None
    await conn.execute(RESET, (_keys(ip),))
    return str(row[0])


# --- Owner accounts and limit reset (`app/cli/oauth.py`, `ops/oauth.sh`) ---

# Either UNIQUE (`login`, `reader_id`) taken → no row.
ADD_USER = """
    INSERT INTO users (login, reader_id, password_hash, totp_secret) VALUES (%s, %s, %s, %s)
    ON CONFLICT DO NOTHING RETURNING id
"""
# `last_totp_step` is kept: it only grows (replay guard).
RESET_USER = """
    UPDATE users SET password_hash = %s, totp_secret = %s, reset_at = now()
    WHERE reader_id = %s RETURNING login
"""
UNLOCK = "DELETE FROM login_attempts"


async def add_user(
    conn: AsyncConnection, login: str, reader_id: int, password_hash: str, totp_token: bytes
) -> bool:
    """Insert the user of `reader_id`; False if that reader or that login has one already.
    `totp_token` = `secret.encrypt` of the TOTP secret."""
    cur = await conn.execute(ADD_USER, (login, reader_id, password_hash, totp_token))
    return await cur.fetchone() is not None


async def reset_user(
    conn: AsyncConnection, reader_id: int, password_hash: str, totp_token: bytes
) -> str | None:
    """New password and TOTP secret of the user of `reader_id`, `reset_at` = now; its login,
    or None if the reader has no user. Tokens are not revoked."""
    row = await (await conn.execute(RESET_USER, (password_hash, totp_token, reader_id))).fetchone()
    return row and row[0]


async def unlock(conn: AsyncConnection) -> int:
    """Delete every `login_attempts` row (counts, fails, delays); the number deleted."""
    return (await conn.execute(UNLOCK)).rowcount


# --- Reports (`app/cli/oauth.py` `events`, `after-restore`) ---

FAILING = """
    SELECT key, fails, next_at FROM login_attempts WHERE fails > 0
    ORDER BY fails DESC, key LIMIT %s
"""
LAST_RESET = "SELECT count(*), max(reset_at) FROM users"


async def failing_keys(conn: AsyncConnection, limit: int) -> list[tuple]:
    """`(key, fails, next_at)` of the `limit` keys with the most failures since their last
    success (`login_attempts` keeps a row about an hour after its window, longer while a delay
    runs)."""
    return await (await conn.execute(FAILING, (limit,))).fetchall()


async def last_reset(conn: AsyncConnection) -> tuple[int, Any]:
    """(number of users, the latest `users.reset_at` or None)."""
    return await (await conn.execute(LAST_RESET)).fetchone()
