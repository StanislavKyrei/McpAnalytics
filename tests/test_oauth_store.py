"""OAuth storage (`app/oauth/store.py`): digest, events, clients, login window."""

import asyncio
import hashlib
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from app.common.state import get_state, set_state
from app.oauth import store

pytestmark = pytest.mark.anyio

CLIENT = "INSERT INTO oauth_clients (client_id, info, created_at) VALUES (%s, '{}', now() - %s)"
TOKEN = (
    "INSERT INTO oauth_tokens (token_hash, kind, client_id, subject, scopes, requested_scopes,"
    " resource, family_id, expires_at, revoked_at)"
    " VALUES (%s, 'access', %s, '1', '{tg:read}', '{tg:read}', 'https://localhost/mcp',"
    " gen_random_uuid(), now() + %s, %s)"
)
OLD = timedelta(hours=2)  # beyond `oauth_client_idle_s` (1 h)
NEW = timedelta(minutes=5)
HOUR = timedelta(hours=1)


async def _clients(db) -> list[str]:
    cur = await db.execute("SELECT client_id FROM oauth_clients ORDER BY client_id")
    return [r[0] for r in await cur.fetchall()]


def test_digest_is_sha256_hex():
    assert store.digest("tok") == hashlib.sha256(b"tok").hexdigest()
    assert store.digest("tok") != store.digest("tok2")
    assert len(store.digest("")) == 64


async def test_event_row(db):
    await store.event(db, "register", "c1", False, "auth_method=client_secret_post", "1.2.3.4")
    await store.event(db, "login", None, True)
    cur = await db.execute("SELECT event, client_id, ok, detail, ip FROM oauth_events ORDER BY id")
    assert await cur.fetchall() == [
        ("register", "c1", False, "auth_method=client_secret_post", "1.2.3.4"),
        ("login", None, True, None, None),
    ]


async def test_event_cleans_old_rows_ips_and_overflow(db):
    """Each write: rows older than `oauth_events_days` go, IPs older than `IP_DAYS` are
    cleared, only the newest `oauth_events_max` rows stay."""
    await set_state(db, "oauth_events_days", 60)
    old = "INSERT INTO oauth_events (event, ok, ip, at) VALUES (%s, true, '9.9.9.9', now() - %s)"
    await db.execute(old, ("ancient", timedelta(days=61)))
    await db.execute(old, ("aged", timedelta(days=31)))
    await db.execute(old, ("fresh", timedelta(days=1)))
    await store.event(db, "new", None, True, ip="1.1.1.1")
    cur = await db.execute("SELECT event, ip FROM oauth_events ORDER BY id")
    assert await cur.fetchall() == [
        ("aged", None),
        ("fresh", "9.9.9.9"),
        ("new", "1.1.1.1"),
    ]

    await set_state(db, "oauth_events_max", 2)
    await store.event(db, "newest", None, False)
    cur = await db.execute("SELECT event FROM oauth_events ORDER BY id")
    assert [r[0] for r in await cur.fetchall()] == ["new", "newest"]


async def test_add_and_get_client(db):
    info = {"client_id": "c1", "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"]}
    assert await store.add_client(db, "c1", info) is True
    assert await store.get_client(db, "c1") == info
    assert await store.get_client(db, "nope") is None
    # a rerun keeps the first row
    assert await store.add_client(db, "c1", {"other": 1}) is True
    assert await store.get_client(db, "c1") == info
    assert await store.recent_clients(db) == 1


async def test_add_client_cleans_idle_clients_without_tokens(db):
    """Idle = older than `oauth_client_idle_s` without a live token; expired or revoked
    tokens do not keep a client."""
    for client_id, age in [("idle", OLD), ("young", NEW), ("live", OLD), ("dead", OLD)]:
        await db.execute(CLIENT, (client_id, age))
    await db.execute(TOKEN, ("t-live", "live", HOUR, None))
    await db.execute(TOKEN, ("t-exp", "dead", -HOUR, None))
    await db.execute(TOKEN, ("t-rev", "dead", HOUR, datetime.now(UTC)))
    assert await store.add_client(db, "c-new", {}) is True
    assert await _clients(db) == ["c-new", "live", "young"]
    # `young` is not counted as recent: registered 5 minutes ago
    assert await store.recent_clients(db) == 1


async def test_add_client_evicts_oldest_without_tokens_or_refuses(db):
    await set_state(db, "oauth_clients_max", 3)
    await db.execute(CLIENT, ("a-with-token", timedelta(minutes=50)))
    await db.execute(CLIENT, ("b-oldest-free", timedelta(minutes=40)))
    await db.execute(CLIENT, ("c-free", timedelta(minutes=30)))
    await db.execute(TOKEN, ("t-a", "a-with-token", HOUR, None))
    assert await store.add_client(db, "d", {}) is True
    assert await _clients(db) == ["a-with-token", "c-free", "d"]

    # full of clients with tokens → refused, nothing removed or added
    for client_id in ("c-free", "d"):
        await db.execute(TOKEN, (f"t-{client_id}", client_id, HOUR, None))
    assert await store.add_client(db, "e", {}) is False
    assert await _clients(db) == ["a-with-token", "c-free", "d"]


async def test_add_client_keeps_clients_mid_login(db):
    """A live pending request or an unused live code keeps a client (idle or at the cap); an
    expired pending, a used or an expired code does not."""
    await set_state(db, "oauth_clients_max", 4)
    for client_id in ("a-pending", "b-code", "c-done", "d-old-pending"):
        await db.execute(CLIENT, (client_id, OLD))
    pending = (
        "INSERT INTO oauth_authz_requests (tx_hash, client_id, params, expires_at)"
        " VALUES (%s, %s, '{}', now() + %s)"
    )
    await db.execute(pending, ("p1", "a-pending", HOUR))
    await db.execute(pending, ("p2", "d-old-pending", -HOUR))
    code = (
        "INSERT INTO oauth_codes (code_hash, client_id, subject, scopes, requested_scopes,"
        " resource, code_challenge, redirect_uri, redirect_uri_provided_explicitly, expires_at,"
        " used_at) VALUES (%s, %s, '1', '{}', '{}', 'r', 'c', 'u', true, now() + %s, %s)"
    )
    await db.execute(code, ("k1", "b-code", HOUR, None))
    await db.execute(code, ("k2", "c-done", HOUR, datetime.now(UTC)))
    assert await store.add_client(db, "e", {}) is True  # idle cleanup: c-done, d-old-pending
    assert await _clients(db) == ["a-pending", "b-code", "e"]
    await set_state(db, "oauth_clients_max", 3)
    assert await store.add_client(db, "f", {}) is True  # evicts e, the only free one
    assert await _clients(db) == ["a-pending", "b-code", "f"]


async def test_add_client_cap_holds_under_parallel_registrations(db_commit):
    """The second registration waits for the first one's commit, then counts its row."""
    async with (
        await psycopg.AsyncConnection.connect(db_commit) as a,
        await psycopg.AsyncConnection.connect(db_commit) as b,
    ):
        await set_state(a, "oauth_clients_max", 2)
        await a.execute(CLIENT, ("busy", NEW))
        await a.execute(TOKEN, ("t-busy", "busy", HOUR, None))
        await a.commit()
        assert await store.add_client(a, "a", {}) is True
        second = asyncio.create_task(store.add_client(b, "b", {}))
        await asyncio.sleep(0.3)
        assert not second.done()
        await a.commit()
        assert await second is True  # evicted `a`, the oldest free client
        await b.commit()
        assert await _clients(b) == ["b", "busy"]


async def test_login_window(db):
    assert await store.login_open(db) is False  # default None
    now = (await (await db.execute("SELECT now()")).fetchone())[0]
    until = await store.open_login(db, 10)
    assert until == now + timedelta(minutes=10)
    assert until.tzinfo == UTC
    assert await get_state(db, "oauth_login_until") == until.isoformat()
    assert await store.login_open(db) is True

    await store.close_login(db)
    assert await get_state(db, "oauth_login_until") is None
    assert await store.login_open(db) is False

    await set_state(db, "oauth_login_until", (now - timedelta(seconds=1)).isoformat())
    assert await store.login_open(db) is False


PARAMS = {
    "state": "st",
    "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
    "redirect_uri_provided_explicitly": True,
    "code_challenge": "ch",
    "scopes": ["tg:read", "tg:write"],
    "resource": "https://localhost/mcp",
}
GRANT = {
    "client_id": "c1",
    "subject": "1",
    "scopes": ["tg:read"],
    "requested_scopes": ["tg:read", "tg:write"],
    "resource": "https://localhost/mcp",
}
CODE_GRANT = {
    **GRANT,
    "code_challenge": "ch",
    "redirect_uri": PARAMS["redirect_uri"],
    "redirect_uri_provided_explicitly": True,
}


async def _now(db) -> int:
    return (await (await db.execute("SELECT extract(epoch FROM now())::bigint")).fetchone())[0]


async def test_pending_find_csrf_login_and_take(db):
    await db.execute(CLIENT, ("c1", NEW))
    assert await store.add_pending(db, "tx1", "c1", PARAMS) is True
    stored = await (await db.execute("SELECT tx_hash FROM oauth_authz_requests")).fetchall()
    assert stored == [(store.digest("tx1"),)]
    row = await store.get_pending(db, "tx1")
    assert (row["client_id"], row["params"], row["csrf_hash"], row["login_ok_at"]) == (
        "c1",
        PARAMS,
        None,
        None,
    )
    assert row["expires_at"] == await _now(db) + 300
    assert await store.get_pending(db, "nope") is None

    assert await store.set_csrf(db, "tx1", "csrf") is True
    assert (await store.get_pending(db, "tx1"))["csrf_hash"] == store.digest("csrf")
    assert await store.take_pending(db, "tx1") is None  # not logged in yet
    assert await store.set_login_ok(db, "tx1", "2") is True
    assert (await store.get_pending(db, "tx1"))["subject"] == "2"
    taken = await store.take_pending(db, "tx1")
    assert taken["params"] == PARAMS and taken["login_ok_at"] is None  # cleared by the consume
    assert taken["subject"] == "2"
    # consumed: gone for every reader and writer
    assert await store.take_pending(db, "tx1") is None
    assert await store.get_pending(db, "tx1") is None
    assert await store.set_csrf(db, "tx1", "csrf2") is False
    assert await store.set_login_ok(db, "tx1", "1") is False


async def test_take_pending_once_across_transactions(db_commit):
    """READ COMMITTED: a transaction that began before the winner committed re-reads the row
    with its own older `now()`, so `expires_at > now()` alone would let it take the row too."""
    async with await psycopg.AsyncConnection.connect(db_commit) as conn:
        await conn.execute(CLIENT, ("c1", NEW))
        await store.add_pending(conn, "tx", "c1", PARAMS)
        await store.set_login_ok(conn, "tx", "1")
    async with (
        await psycopg.AsyncConnection.connect(db_commit) as late,
        await psycopg.AsyncConnection.connect(db_commit) as first,
    ):
        await late.execute("SELECT now()")  # `late` begins: its `now()` is fixed here
        assert await store.take_pending(first, "tx") is not None
        await first.commit()
        assert await store.take_pending(late, "tx") is None


async def test_pending_cap_counts_live_rows_and_cleans(db):
    await set_state(db, "oauth_pending_max", 2)
    await db.execute(CLIENT, ("c1", NEW))
    await db.execute(
        "INSERT INTO oauth_authz_requests (tx_hash, client_id, params, expires_at)"
        " VALUES ('old', 'c1', '{}', now() - interval '1 second')"
    )
    assert await store.add_pending(db, "a", "c1", PARAMS) is True
    assert await store.add_pending(db, "b", "c1", PARAMS) is True
    assert await store.add_pending(db, "c", "c1", PARAMS) is False
    cur = await db.execute("SELECT tx_hash FROM oauth_authz_requests ORDER BY tx_hash")
    assert sorted(r[0] for r in await cur.fetchall()) == sorted(
        [store.digest("a"), store.digest("b")]
    )
    # a consumed row frees its place
    await store.set_login_ok(db, "a", "1")
    await store.take_pending(db, "a")
    assert await store.add_pending(db, "c", "c1", PARAMS) is True


async def test_code_add_find_and_consume_once(db):
    await db.execute(CLIENT, ("c1", NEW))
    await db.execute(
        "INSERT INTO oauth_codes (code_hash, client_id, subject, scopes, requested_scopes,"
        " resource, code_challenge, redirect_uri, redirect_uri_provided_explicitly, expires_at)"
        " VALUES (%s, 'c1', '1', '{}', '{}', 'r', 'ch', 'u', true, now() - interval '1 second')",
        (store.digest("dead"),),
    )
    assert await store.get_code(db, "dead") is None
    assert await store.use_code(db, "dead") is None

    expires = await store.add_code(db, "code1", CODE_GRANT)
    assert expires == await _now(db) + 60
    cur = await db.execute("SELECT code_hash FROM oauth_codes")
    assert await cur.fetchall() == [(store.digest("code1"),)]  # the expired one is cleaned
    row = await store.get_code(db, "code1")
    assert {k: row[k] for k in CODE_GRANT} == CODE_GRANT
    assert row["used_at"] is None and row["expires_at"] == expires

    used = await store.use_code(db, "code1")
    assert used["used_at"] is not None and used["scopes"] == ["tg:read"]
    assert await store.use_code(db, "code1") is None
    assert (await store.get_code(db, "code1"))["used_at"] is not None  # a replay is visible
    assert await store.get_code(db, "nope") is None


async def test_token_pair_rotate_and_grace(db):
    await db.execute(CLIENT, ("c1", NEW))
    await db.execute(CLIENT, ("c2", NEW))
    await db.execute(TOKEN, ("dead", "c1", -HOUR, None))
    pair = await store.add_pair(db, "acc1", "ref1", {**GRANT, "code_hash": store.digest("code1")})
    now = await _now(db)
    assert pair["access_expires_at"] == now + 3600
    assert pair["refresh_expires_at"] == now + 30 * 86400
    cur = await db.execute("SELECT token_hash, kind, family_id FROM oauth_tokens ORDER BY kind")
    assert await cur.fetchall() == [
        (store.digest("acc1"), "access", pair["family_id"]),
        (store.digest("ref1"), "refresh", pair["family_id"]),
    ]  # the expired token is cleaned

    access = await store.get_token(db, "acc1", "access")
    assert {k: access[k] for k in GRANT} == GRANT
    assert access["code_hash"] == store.digest("code1")
    assert await store.get_token(db, "acc1", "refresh") is None
    assert (await store.get_token(db, "ref1", "refresh"))["in_grace"] is False

    assert (await store.rotate(db, "ref1"))["family_id"] == pair["family_id"]
    assert await store.rotate(db, "ref1") is None
    assert await store.rotate(db, "acc1") is None
    used = await store.get_token(db, "ref1", "refresh")
    assert used["used_at"] is not None and used["in_grace"] is True

    assert await store.use_grace(db, "ref1", "c2") is None  # another client
    assert (await store.use_grace(db, "ref1", "c1"))["client_id"] == "c1"
    assert await store.use_grace(db, "ref1", "c1") is None  # once
    assert (await store.get_token(db, "ref1", "refresh"))["in_grace"] is False

    again = await store.add_pair(db, "acc2", "ref2", access, pair["family_id"])
    assert again["family_id"] == pair["family_id"]
    assert (await store.get_token(db, "ref2", "refresh"))["code_hash"] == store.digest("code1")


async def test_grace_ends_after_refresh_grace_s(db):
    await db.execute(CLIENT, ("c1", NEW))
    await store.add_pair(db, "acc", "ref", GRANT)
    await db.execute(
        "UPDATE oauth_tokens SET used_at = now() - interval '11 seconds' WHERE token_hash = %s",
        (store.digest("ref"),),
    )
    assert (await store.get_token(db, "ref", "refresh"))["in_grace"] is False
    assert await store.use_grace(db, "ref", "c1") is None


async def test_revoke_family_code_and_all(db):
    await db.execute(CLIENT, ("c1", NEW))
    one = await store.add_pair(db, "a1", "r1", {**GRANT, "code_hash": store.digest("code1")})
    await store.add_pair(
        db, "a1b", "r1b", {**GRANT, "code_hash": store.digest("code1")}, one["family_id"]
    )
    two = await store.add_pair(db, "a2", "r2", GRANT)
    await store.add_pair(db, "a3", "r3", GRANT)

    assert await store.revoke_code(db, "code1") == 4
    assert await store.get_token(db, "a1b", "access") is None
    assert await store.rotate(db, "r1") is None
    assert await store.revoke_family(db, two["family_id"]) == 2
    assert await store.get_token(db, "r2", "refresh") is None
    assert await store.get_token(db, "a3", "access") is not None

    await store.add_code(db, "code2", CODE_GRANT)
    await store.add_pending(db, "tx", "c1", PARAMS)
    await store.set_login_ok(db, "tx", "1")
    assert await store.revoke_all(db) == 2
    assert await store.get_token(db, "a3", "access") is None
    assert await store.use_code(db, "code2") is None
    assert await store.take_pending(db, "tx") is None
