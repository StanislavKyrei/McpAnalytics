"""All OAuth SQL (`docs/architecture/oauth.md` «Tables», «Window», «Registration (DCR)», «Tokens»).

Codes, tokens, `tx` and CSRF values reach the DB only as `digest()`. Times are the DB `now()`.
Each insert into a table cleans its expired rows. The caller owns the transaction.
"""

import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.common.state import get_state, set_state

# IPs in `oauth_events` are kept at most this long, whatever `oauth_events_days` says.
IP_DAYS = 30

ADD_EVENT = """
INSERT INTO oauth_events (event, client_id, ok, detail, ip)
VALUES (%(event)s, %(client_id)s, %(ok)s, %(detail)s, %(ip)s)
"""
# Older than `oauth_events_days`, or beyond the newest `oauth_events_max` rows.
CLEAN_EVENTS = """
DELETE FROM oauth_events
WHERE at < now() - make_interval(days => %(days)s)
   OR id <= (SELECT id FROM oauth_events ORDER BY id DESC OFFSET %(max)s LIMIT 1)
"""
CLEAN_IPS = """
UPDATE oauth_events SET ip = NULL
WHERE ip IS NOT NULL AND at < now() - make_interval(days => %(days)s)
"""

# A client "in use" has a live (unexpired, unrevoked) token, a live pending request or an unused
# live code (a login under way); only the others may be removed.
FREE = """
NOT EXISTS (
  SELECT 1 FROM oauth_tokens t
  WHERE t.client_id = c.client_id AND t.expires_at > now() AND t.revoked_at IS NULL
) AND NOT EXISTS (
  SELECT 1 FROM oauth_authz_requests p WHERE p.client_id = c.client_id AND p.expires_at > now()
) AND NOT EXISTS (
  SELECT 1 FROM oauth_codes k
  WHERE k.client_id = c.client_id AND k.expires_at > now() AND k.used_at IS NULL
)
"""
CLEAN_CLIENTS = f"""
DELETE FROM oauth_clients c
WHERE c.created_at < now() - make_interval(secs => %(idle_s)s) AND {FREE}
"""
COUNT_CLIENTS = "SELECT count(*) FROM oauth_clients"
EVICT_CLIENT = f"""
DELETE FROM oauth_clients WHERE client_id = (
  SELECT c.client_id FROM oauth_clients c WHERE {FREE}
  ORDER BY c.created_at, c.client_id LIMIT 1
)
"""
ADD_CLIENT = """
INSERT INTO oauth_clients (client_id, info) VALUES (%s, %s)
ON CONFLICT (client_id) DO NOTHING
"""
GET_CLIENT = "SELECT info FROM oauth_clients WHERE client_id = %s"
RECENT_CLIENTS = "SELECT count(*) FROM oauth_clients WHERE created_at > now() - interval '1 minute'"

LOGIN_UNTIL = "oauth_login_until"
IS_FUTURE = "SELECT %s::timestamptz > now()"
# Held until commit, keyed by a table name: its parallel capped inserts count one by one.
LOCK = "SELECT pg_advisory_xact_lock(hashtext(%s))"
END_IN = "SELECT now() + make_interval(mins => %s)"


def digest(value: str) -> str:
    """sha256 hex of a code, token, `tx` or CSRF value: the only form the DB keeps."""
    return hashlib.sha256(value.encode()).hexdigest()


async def event(
    conn: AsyncConnection,
    event: str,
    client_id: str | None,
    ok: bool,
    detail: str | None = None,
    ip: str | None = None,
) -> None:
    """One `oauth_events` row, then retention: rows older than `oauth_events_days` or beyond
    `oauth_events_max` go, IPs older than `IP_DAYS` are cleared. `detail` never holds a secret,
    code, token, `state` or invite hash (the caller's duty)."""
    keys = {"event": event, "client_id": client_id, "ok": ok, "detail": detail, "ip": ip}
    await conn.execute(ADD_EVENT, keys)
    days = await get_state(conn, "oauth_events_days")
    limit = await get_state(conn, "oauth_events_max")
    await conn.execute(CLEAN_EVENTS, {"days": days, "max": limit})
    await conn.execute(CLEAN_IPS, {"days": IP_DAYS})


async def add_client(conn: AsyncConnection, client_id: str, info: dict[str, Any]) -> bool:
    """Store a registered client; False = full (`oauth_clients_max` clients, all in use).
    Under `LOCK`: first clients not in use (`FREE`) older than `oauth_client_idle_s`
    go; at the cap the oldest one not in use is evicted. A client with a live token, pending
    request or unused code is never removed. A known `client_id` keeps its row (True)."""
    await conn.execute(LOCK, ("oauth_clients",))
    await conn.execute(CLEAN_CLIENTS, {"idle_s": await get_state(conn, "oauth_client_idle_s")})
    limit = await get_state(conn, "oauth_clients_max")
    count = (await (await conn.execute(COUNT_CLIENTS)).fetchone())[0]
    if count >= limit:
        evicted = await conn.execute(EVICT_CLIENT)
        if count - evicted.rowcount >= limit:
            return False
    await conn.execute(ADD_CLIENT, (client_id, Jsonb(info)))
    return True


async def get_client(conn: AsyncConnection, client_id: str) -> dict[str, Any] | None:
    """The stored client info, or None."""
    row = await (await conn.execute(GET_CLIENT, (client_id,))).fetchone()
    return row[0] if row else None


async def recent_clients(conn: AsyncConnection) -> int:
    """Clients registered in the last minute (the `oauth_register_per_min` check)."""
    return (await (await conn.execute(RECENT_CLIENTS)).fetchone())[0]


async def login_open(conn: AsyncConnection) -> bool:
    """True while `state.oauth_login_until` is set and later than the DB `now()`."""
    until = await get_state(conn, LOGIN_UNTIL)
    if until is None:
        return False
    return (await (await conn.execute(IS_FUTURE, (until,))).fetchone())[0]


async def open_login(conn: AsyncConnection, minutes: int) -> datetime:
    """Open the login window for `minutes` from the DB `now()`; returns its end (UTC). The
    caller applies the default and the ceiling (`oauth_login_open_min`, `_max_min`)."""
    until = (await (await conn.execute(END_IN, (minutes,))).fetchone())[0].astimezone(UTC)
    await set_state(conn, LOGIN_UNTIL, until.isoformat())
    return until


async def close_login(conn: AsyncConnection) -> None:
    """Close the login window (`state.oauth_login_until` = null)."""
    await set_state(conn, LOGIN_UNTIL, None)


# --- Pending authorize requests (`oauth_authz_requests`), keyed by `digest(tx)` ---

PENDING = """
tx_hash, client_id, params, csrf_hash, login_ok_at, subject, created_at,
extract(epoch FROM expires_at)::bigint AS expires_at
"""
CLEAN_PENDING = "DELETE FROM oauth_authz_requests WHERE expires_at <= now()"
COUNT_PENDING = "SELECT count(*) FROM oauth_authz_requests"
ADD_PENDING = """
INSERT INTO oauth_authz_requests (tx_hash, client_id, params, expires_at)
VALUES (%s, %s, %s, now() + make_interval(secs => %s))
"""
GET_PENDING = (
    f"SELECT {PENDING} FROM oauth_authz_requests WHERE tx_hash = %s AND expires_at > now()"
)
SET_CSRF = """
UPDATE oauth_authz_requests SET csrf_hash = %s WHERE tx_hash = %s AND expires_at > now()
"""
SET_LOGIN_OK = """
UPDATE oauth_authz_requests SET login_ok_at = now(), subject = %s
WHERE tx_hash = %s AND expires_at > now()
"""
# `login_ok_at = NULL` makes the consume one-shot: a transaction that began before the winner
# committed re-checks the row with its own older `now()`, so `expires_at > now()` alone passes.
TAKE_PENDING = f"""
UPDATE oauth_authz_requests SET expires_at = now(), login_ok_at = NULL
WHERE tx_hash = %s AND expires_at > now() AND login_ok_at IS NOT NULL
RETURNING {PENDING}
"""
CONSENT_VIEW = """
SELECT p.client_id, p.params, c.info ->> 'client_name' AS client_name,
  extract(epoch FROM now() - c.created_at)::bigint AS client_age_s,
  extract(epoch FROM now() - p.created_at)::bigint AS pending_age_s
FROM oauth_authz_requests p JOIN oauth_clients c USING (client_id)
WHERE p.tx_hash = %s AND p.expires_at > now() AND p.login_ok_at IS NOT NULL
"""

# --- Authorization codes (`oauth_codes`), one-shot ---

CODE = """
code_hash, client_id, subject, scopes, requested_scopes, resource, code_challenge,
redirect_uri, redirect_uri_provided_explicitly, used_at,
extract(epoch FROM expires_at)::bigint AS expires_at
"""
CLEAN_CODES = "DELETE FROM oauth_codes WHERE expires_at <= now()"
ADD_CODE = """
INSERT INTO oauth_codes (code_hash, client_id, subject, scopes, requested_scopes, resource,
  code_challenge, redirect_uri, redirect_uri_provided_explicitly, expires_at)
VALUES (%(code_hash)s, %(client_id)s, %(subject)s, %(scopes)s, %(requested_scopes)s,
  %(resource)s, %(code_challenge)s, %(redirect_uri)s, %(redirect_uri_provided_explicitly)s,
  now() + make_interval(secs => %(ttl)s))
RETURNING extract(epoch FROM expires_at)::bigint
"""
GET_CODE = f"SELECT {CODE} FROM oauth_codes WHERE code_hash = %s AND expires_at > now()"
USE_CODE = f"""
UPDATE oauth_codes SET used_at = now()
WHERE code_hash = %s AND used_at IS NULL AND expires_at > now()
RETURNING {CODE}
"""

# --- Access and refresh tokens (`oauth_tokens`); a family = one code and its rotations ---

TOKEN = """
token_hash, kind, client_id, subject, scopes, requested_scopes, resource, family_id,
code_hash, used_at, grace_used_at, extract(epoch FROM expires_at)::bigint AS expires_at
"""
CLEAN_TOKENS = "DELETE FROM oauth_tokens WHERE expires_at <= now()"
ADD_TOKEN = """
INSERT INTO oauth_tokens (token_hash, kind, client_id, subject, scopes, requested_scopes,
  resource, family_id, code_hash, expires_at)
VALUES (%(token_hash)s, %(kind)s, %(client_id)s, %(subject)s, %(scopes)s, %(requested_scopes)s,
  %(resource)s, %(family_id)s, %(code_hash)s, now() + %(ttl)s)
RETURNING extract(epoch FROM expires_at)::bigint
"""
# Live = not expired, not revoked; `in_grace` = used once within `refresh_grace_s`, grace unused.
GET_TOKEN = f"""
SELECT {TOKEN},
  (used_at IS NOT NULL AND grace_used_at IS NULL
   AND used_at > now() - make_interval(secs => %(grace_s)s)) AS in_grace
FROM oauth_tokens
WHERE token_hash = %(token_hash)s AND kind = %(kind)s
  AND expires_at > now() AND revoked_at IS NULL
"""
ROTATE = f"""
UPDATE oauth_tokens SET used_at = now()
WHERE token_hash = %s AND kind = 'refresh' AND used_at IS NULL
  AND expires_at > now() AND revoked_at IS NULL
RETURNING {TOKEN}
"""
GRACE = f"""
UPDATE oauth_tokens SET grace_used_at = now()
WHERE token_hash = %(token_hash)s AND kind = 'refresh' AND client_id = %(client_id)s
  AND used_at > now() - make_interval(secs => %(grace_s)s) AND grace_used_at IS NULL
  AND expires_at > now() AND revoked_at IS NULL
RETURNING {TOKEN}
"""
REVOKE_FAMILY = """
UPDATE oauth_tokens SET revoked_at = now() WHERE family_id = %s AND revoked_at IS NULL
"""
REVOKE_CODE = """
UPDATE oauth_tokens SET revoked_at = now() WHERE code_hash = %s AND revoked_at IS NULL
"""
REVOKE_TOKENS = "UPDATE oauth_tokens SET revoked_at = now() WHERE revoked_at IS NULL"
USE_CODES = "UPDATE oauth_codes SET used_at = now() WHERE used_at IS NULL"
END_PENDING = "UPDATE oauth_authz_requests SET expires_at = now() WHERE expires_at > now()"


async def _one(conn: AsyncConnection, sql: str, args: Any) -> dict[str, Any] | None:
    cur = conn.cursor(row_factory=dict_row)
    return await (await cur.execute(sql, args)).fetchone()


async def add_pending(
    conn: AsyncConnection, tx: str, client_id: str, params: dict[str, Any]
) -> bool:
    """Store a pending authorize request living `oauth_pending_s`; False = `oauth_pending_max`
    live rows already (nothing written). Under `LOCK`; expired and consumed rows are deleted
    first."""
    await conn.execute(LOCK, ("oauth_authz_requests",))
    await conn.execute(CLEAN_PENDING)
    count = (await (await conn.execute(COUNT_PENDING)).fetchone())[0]
    if count >= await get_state(conn, "oauth_pending_max"):
        return False
    ttl = await get_state(conn, "oauth_pending_s")
    await conn.execute(ADD_PENDING, (digest(tx), client_id, Jsonb(params), ttl))
    return True


async def get_pending(conn: AsyncConnection, tx: str) -> dict[str, Any] | None:
    """The live pending row of `tx` (`client_id`, `params`, `csrf_hash`, `login_ok_at`,
    `subject`, `created_at`, `expires_at` epoch), or None (unknown, expired or consumed)."""
    return await _one(conn, GET_PENDING, (digest(tx),))


async def set_csrf(conn: AsyncConnection, tx: str, csrf: str) -> bool:
    """Store `digest(csrf)` on the live pending row of `tx`; False = no such row."""
    cur = await conn.execute(SET_CSRF, (digest(csrf), digest(tx)))
    return cur.rowcount == 1


async def set_login_ok(conn: AsyncConnection, tx: str, subject: str) -> bool:
    """Mark the live pending row of `tx` as logged in by `subject` (`login_ok_at` = now);
    False = no row."""
    cur = await conn.execute(SET_LOGIN_OK, (subject, digest(tx)))
    return cur.rowcount == 1


async def take_pending(conn: AsyncConnection, tx: str) -> dict[str, Any] | None:
    """Consume the live, logged-in pending row of `tx` (`expires_at` becomes now,
    `login_ok_at` NULL) and return it as `get_pending` does (after the update); None =
    unknown, expired, consumed or not logged in."""
    return await _one(conn, TAKE_PENDING, (digest(tx),))


async def consent_view(conn: AsyncConnection, tx: str) -> dict[str, Any] | None:
    """What GET `/consent` shows for the live, logged-in pending row of `tx`: `client_id`,
    `params`, `client_name`, ages in seconds by the DB `now()` (`client_age_s`,
    `pending_age_s`); None = unknown, expired, consumed or not logged in."""
    return await _one(conn, CONSENT_VIEW, (digest(tx),))


async def add_code(conn: AsyncConnection, code: str, grant: dict[str, Any]) -> int:
    """Store `digest(code)` living `oauth_code_s`; `grant` holds the other `oauth_codes`
    columns (`client_id`, `subject`, `scopes`, `requested_scopes`, `resource`,
    `code_challenge`, `redirect_uri`, `redirect_uri_provided_explicitly`). Returns
    `expires_at` (epoch). Expired codes are deleted first."""
    await conn.execute(CLEAN_CODES)
    ttl = await get_state(conn, "oauth_code_s")
    args = {**grant, "code_hash": digest(code), "ttl": ttl}
    return (await (await conn.execute(ADD_CODE, args)).fetchone())[0]


async def get_code(conn: AsyncConnection, code: str) -> dict[str, Any] | None:
    """The unexpired code row (`used_at` set = a replay), `expires_at` epoch; or None."""
    return await _one(conn, GET_CODE, (digest(code),))


async def use_code(conn: AsyncConnection, code: str) -> dict[str, Any] | None:
    """Consume the code atomically (`used_at` = now); None = unknown, expired or used."""
    return await _one(conn, USE_CODE, (digest(code),))


async def add_pair(
    conn: AsyncConnection,
    access: str,
    refresh: str,
    grant: dict[str, Any],
    family_id: UUID | None = None,
) -> dict[str, Any]:
    """Store an access token (`oauth_access_s`) and a refresh token (`oauth_refresh_days`)
    of one family (new when `family_id` is None). `grant`: `client_id`, `subject`, `scopes`,
    `requested_scopes`, `resource`, `code_hash` (None or the family's code; rotations carry
    it on). Returns `family_id`, `access_expires_at`, `refresh_expires_at` (epoch). Expired
    tokens are deleted first."""
    await conn.execute(CLEAN_TOKENS)
    family_id = family_id or uuid4()
    access_ttl = timedelta(seconds=await get_state(conn, "oauth_access_s"))
    refresh_ttl = timedelta(days=await get_state(conn, "oauth_refresh_days"))
    # `grant` may be a whole token row: take only the columns a new token inherits
    base = {k: grant[k] for k in ("client_id", "subject", "scopes", "requested_scopes", "resource")}
    base.update(code_hash=grant.get("code_hash"), family_id=family_id)
    expires = {}
    for kind, value, ttl in (("access", access, access_ttl), ("refresh", refresh, refresh_ttl)):
        args = {**base, "token_hash": digest(value), "kind": kind, "ttl": ttl}
        expires[kind] = (await (await conn.execute(ADD_TOKEN, args)).fetchone())[0]
    return {
        "family_id": family_id,
        "access_expires_at": expires["access"],
        "refresh_expires_at": expires["refresh"],
    }


async def get_token(conn: AsyncConnection, token: str, kind: str) -> dict[str, Any] | None:
    """The live (unexpired, unrevoked) token row of `kind`, `expires_at` epoch, plus
    `in_grace`: used once within `refresh_grace_s` and grace unused; or None."""
    grace_s = await get_state(conn, "refresh_grace_s")
    args = {"token_hash": digest(token), "kind": kind, "grace_s": grace_s}
    return await _one(conn, GET_TOKEN, args)


async def rotate(conn: AsyncConnection, refresh: str) -> dict[str, Any] | None:
    """Mark a live unused refresh token used (kept until expiry for replay detection) and
    return its row; None = unknown, dead or already used."""
    return await _one(conn, ROTATE, (digest(refresh),))


async def use_grace(conn: AsyncConnection, refresh: str, client_id: str) -> dict[str, Any] | None:
    """The one reuse of a rotated refresh token: used within `refresh_grace_s`, by the same
    client, grace unused → `grace_used_at` = now, its row; else None."""
    grace_s = await get_state(conn, "refresh_grace_s")
    args = {"token_hash": digest(refresh), "client_id": client_id, "grace_s": grace_s}
    return await _one(conn, GRACE, args)


async def revoke_family(conn: AsyncConnection, family_id: UUID) -> int:
    """Revoke every live token of the family; returns how many."""
    return (await conn.execute(REVOKE_FAMILY, (family_id,))).rowcount


async def revoke_code(conn: AsyncConnection, code: str) -> int:
    """Revoke the tokens issued from `code` and their rotations (a code replay); how many."""
    return (await conn.execute(REVOKE_CODE, (digest(code),))).rowcount


async def revoke_all(conn: AsyncConnection) -> int:
    """Revoke every token, burn every unused code, end every pending request; returns the
    number of tokens revoked."""
    count = (await conn.execute(REVOKE_TOKENS)).rowcount
    await conn.execute(USE_CODES)
    await conn.execute(END_PENDING)
    return count


# --- Reports of `app/cli/oauth.py` (`clients`, `tokens`, `events`); hashes leave as prefixes ---

# Only this many leading hex chars of a token hash ever leave the DB.
PREFIX = 8
# The failure count window of `events`.
FAIL_HOURS = 24

LIST_CLIENTS = """
SELECT c.client_id, c.info->>'client_name' AS name, c.created_at,
  (SELECT count(*) FROM oauth_tokens t WHERE t.client_id = c.client_id
   AND t.expires_at > now() AND t.revoked_at IS NULL) AS live,
  count(*) OVER () AS total
FROM oauth_clients c ORDER BY c.created_at DESC, c.client_id LIMIT %s
"""
LIST_TOKENS = f"""
SELECT left(token_hash, {PREFIX}) AS prefix, kind, client_id, subject, scopes, created_at,
  expires_at, used_at, revoked_at, count(*) OVER () AS total
FROM oauth_tokens WHERE expires_at > now()
ORDER BY created_at DESC, kind, token_hash LIMIT %s
"""
RECENT_EVENTS = """
SELECT at, event, client_id, ok, detail, ip FROM oauth_events ORDER BY id DESC LIMIT %s
"""
FAILURES = f"""
SELECT event, count(*) AS n FROM oauth_events
WHERE NOT ok AND at > now() - interval '{FAIL_HOURS} hours' GROUP BY event ORDER BY event
"""
REGISTER_REFUSALS = """
SELECT detail, count(*) AS n, max(at) AS last FROM oauth_events
WHERE event = 'register' AND NOT ok GROUP BY detail ORDER BY n DESC, detail LIMIT %s
"""


async def _all(conn: AsyncConnection, sql: str, args: Any = None) -> list[dict[str, Any]]:
    cur = conn.cursor(row_factory=dict_row)
    return await (await cur.execute(sql, args)).fetchall()


async def list_clients(conn: AsyncConnection, limit: int) -> list[dict[str, Any]]:
    """The newest `limit` clients: `client_id`, `name`, `created_at`, `live` (live tokens),
    `total` (all clients)."""
    return await _all(conn, LIST_CLIENTS, (limit,))


async def list_tokens(conn: AsyncConnection, limit: int) -> list[dict[str, Any]]:
    """The newest `limit` unexpired tokens (revoked and used ones too): `prefix` (first
    `PREFIX` hex chars of the hash, never the whole), `kind`, `client_id`, `subject`, `scopes`,
    `created_at`, `expires_at`, `used_at`, `revoked_at`, `total` (all unexpired)."""
    return await _all(conn, LIST_TOKENS, (limit,))


async def recent_events(conn: AsyncConnection, limit: int) -> list[dict[str, Any]]:
    """The newest `limit` `oauth_events` rows, newest first."""
    return await _all(conn, RECENT_EVENTS, (limit,))


async def failures(conn: AsyncConnection) -> list[dict[str, Any]]:
    """Failed events of the last `FAIL_HOURS` by `event`: `event`, `n`."""
    return await _all(conn, FAILURES)


async def register_refusals(conn: AsyncConnection, limit: int) -> list[dict[str, Any]]:
    """Refused registrations (kept `oauth_events_days`) by `detail` (`auth_method=<value>`):
    `detail`, `n`, `last`; the `limit` most frequent."""
    return await _all(conn, REGISTER_REFUSALS, (limit,))
