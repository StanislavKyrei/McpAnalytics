"""OAuth codes and tokens (`app/oauth/provider.py`): `grant`, the code and refresh grants over
SDK `/token`."""

import asyncio
import time
from datetime import timedelta
from urllib.parse import parse_qsl, urlsplit

import psycopg
import pytest
from mcp.server.auth.provider import TokenError
from psycopg.types.json import Jsonb
from starlette.testclient import TestClient

from app.common.db import make_pool
from app.oauth import config, store
from app.oauth.provider import Provider
from tests.oauth_util import BASE_URL, CALLBACK, make_app, mint_token, pkce, register

ALL_SCOPES = "tg:read tg:write tg:delete offline_access"


def sql(url: str, query: str, params: tuple = ()) -> list[tuple]:
    with psycopg.connect(url, autocommit=True) as conn:
        cur = conn.execute(query, params)
        return cur.fetchall() if cur.description else []


@pytest.fixture
def client(db_commit):
    with TestClient(make_app(make_pool(db_commit)), base_url=BASE_URL) as c:
        yield c


async def consent(url: str, tx: str, scopes: list[str]) -> str:
    """What `/consent` will do: log in, consume the pending row, `grant` in one transaction."""
    async with await psycopg.AsyncConnection.connect(url) as conn:
        assert await store.set_login_ok(conn, tx, "1")
        pending = await store.take_pending(conn, tx)
        return await Provider(lambda: None).grant(conn, pending, scopes)


def code_for(client: TestClient, url: str, scopes: list[str], scope: str = ALL_SCOPES):
    """Register, `/authorize` with `scope`, consent `scopes`: (client_id, code, verifier)."""
    verifier, challenge = pkce()
    cid = register(client).json()["client_id"]
    sql(
        url,
        "INSERT INTO state (key, value) VALUES ('oauth_login_until', %s)"
        " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
        (Jsonb("2999-01-01T00:00:00+00:00"),),
    )
    query = {
        "client_id": cid,
        "redirect_uri": CALLBACK,
        "response_type": "code",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": "st-1",
        "scope": scope,
    }
    r = client.get("/authorize", params=query, follow_redirects=False)
    tx = dict(parse_qsl(urlsplit(r.headers["location"]).query))["tx"]
    location = asyncio.run(consent(url, tx, scopes))
    assert location.startswith(CALLBACK + "?")
    back = dict(parse_qsl(urlsplit(location).query))
    assert back.keys() == {"code", "state"} and back["state"] == "st-1"
    return cid, back["code"], verifier


def token(client: TestClient, cid: str, code: str, verifier: str):
    body = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": CALLBACK,
        "client_id": cid,
        "code_verifier": verifier,
    }
    return client.post("/token", data=body)


def tokens(url: str) -> list[tuple]:
    return sql(
        url,
        "SELECT kind, client_id, subject, scopes, requested_scopes, resource, family_id,"
        " code_hash, revoked_at IS NOT NULL FROM oauth_tokens ORDER BY kind",
    )


def code_used(url: str) -> list[bool]:
    return [row[0] for row in sql(url, "SELECT used_at IS NOT NULL FROM oauth_codes")]


# --- grant ---


def test_grant_writes_code_and_redirects(client, db_commit):
    cid, code, _ = code_for(client, db_commit, ["tg:delete", "tg:read", "admin"])
    [row] = sql(
        db_commit,
        "SELECT code_hash, client_id, subject, scopes, requested_scopes, resource,"
        " redirect_uri, redirect_uri_provided_explicitly, used_at, expires_at - created_at"
        " FROM oauth_codes",
    )
    assert len(code) >= 43
    # Request order; a scope not requested is dropped; `offline_access` follows the request.
    assert row == (
        store.digest(code),
        cid,
        "1",
        ["tg:read", "tg:delete", "offline_access"],
        ALL_SCOPES.split(),
        "https://localhost/mcp",
        CALLBACK,
        True,
        None,
        timedelta(seconds=60),
    )


def test_grant_no_offline_access_unless_requested(client, db_commit):
    code_for(client, db_commit, ["tg:read", "offline_access"], scope="tg:read tg:write")
    assert sql(db_commit, "SELECT scopes FROM oauth_codes") == [(["tg:read"],)]


# --- code grant over `/token` ---


def test_exchange_issues_pair_in_new_family(client, db_commit):
    cid, code, verifier = code_for(client, db_commit, ["tg:read", "tg:write"])
    r = token(client, cid, code, verifier)
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    body = r.json()
    assert body["token_type"] == "Bearer" and body["expires_in"] == 3600
    assert body["scope"] == "tg:read tg:write offline_access"
    assert len(body["access_token"]) >= 43 and len(body["refresh_token"]) >= 43
    assert code_used(db_commit) == [True]
    access, refresh = tokens(db_commit)
    granted = ["tg:read", "tg:write", "offline_access"]
    common = (cid, "1", granted, ALL_SCOPES.split(), "https://localhost/mcp")
    assert access[:6] == ("access", *common) and refresh[:6] == ("refresh", *common)
    assert access[6] == refresh[6]  # one family
    assert access[7] == refresh[7] == store.digest(code)
    assert not access[8] and not refresh[8]
    hashes = sql(db_commit, "SELECT token_hash FROM oauth_tokens ORDER BY kind")
    assert hashes == [(store.digest(body["access_token"]),), (store.digest(body["refresh_token"]),)]


def test_bad_verifier_keeps_the_code(client, db_commit):
    cid, code, verifier = code_for(client, db_commit, ["tg:read"])
    r = token(client, cid, code, verifier + "x")
    assert r.status_code == 400
    assert r.json() == {"error": "invalid_grant", "error_description": "incorrect code_verifier"}
    assert code_used(db_commit) == [False] and tokens(db_commit) == []
    assert token(client, cid, code, verifier).status_code == 200


def test_replay_revokes_tokens(client, db_commit):
    cid, code, verifier = code_for(client, db_commit, ["tg:read"])
    assert token(client, cid, code, verifier).status_code == 200
    r = token(client, cid, code, verifier)
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    assert [row[8] for row in tokens(db_commit)] == [True, True]


def test_replay_after_cleanup_still_revokes(client, db_commit):
    """The used code row is gone (cleanup on the next `add_code`): tokens still revoked."""
    cid, code, verifier = code_for(client, db_commit, ["tg:read"])
    assert token(client, cid, code, verifier).status_code == 200
    sql(db_commit, "DELETE FROM oauth_codes")
    assert token(client, cid, code, verifier).json()["error"] == "invalid_grant"
    assert [row[8] for row in tokens(db_commit)] == [True, True]


def test_replay_spares_other_families(client, db_commit):
    cid, code, verifier = code_for(client, db_commit, ["tg:read"])
    cid2, code2, verifier2 = code_for(client, db_commit, ["tg:read"])
    assert token(client, cid, code, verifier).status_code == 200
    assert token(client, cid2, code2, verifier2).status_code == 200
    assert token(client, cid, code, verifier).status_code == 400
    revoked = sql(db_commit, "SELECT client_id, revoked_at IS NOT NULL FROM oauth_tokens")
    assert sorted(revoked) == sorted([(cid, True), (cid, True), (cid2, False), (cid2, False)])


def test_expired_code_refused(client, db_commit):
    cid, code, verifier = code_for(client, db_commit, ["tg:read"])
    sql(db_commit, "UPDATE oauth_codes SET expires_at = now() - interval '1 second'")
    r = token(client, cid, code, verifier)
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    assert tokens(db_commit) == []


def test_json_body_is_invalid_client(client, db_commit):
    cid, code, verifier = code_for(client, db_commit, ["tg:read"])
    body = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": CALLBACK,
        "client_id": cid,
        "code_verifier": verifier,
    }
    r = client.post("/token", json=body)
    assert r.status_code == 401 and r.json()["error"] == "invalid_client"
    assert code_used(db_commit) == [False]


@pytest.mark.anyio
async def test_second_exchange_of_loaded_code_refused(db_commit):
    """Two exchanges that both passed the load: only one consumes the code."""
    grant = {
        "client_id": "c1",
        "subject": "1",
        "scopes": ["tg:read"],
        "requested_scopes": ["tg:read"],
        "resource": "https://localhost/mcp",
        "code_challenge": "x",
        "redirect_uri": CALLBACK,
        "redirect_uri_provided_explicitly": True,
    }
    async with make_pool(db_commit) as pool:
        provider = Provider(lambda: pool)
        async with pool.connection() as conn:
            await store.add_client(conn, "c1", {"client_id": "c1"})
            await store.add_code(conn, "code-1", grant)
        loaded = await provider.load_authorization_code(None, "code-1")
        assert loaded.scopes == ["tg:read"] and loaded.subject == "1"
        assert (await provider.exchange_authorization_code(None, loaded)).scope == "tg:read"
        with pytest.raises(TokenError) as err:
            await provider.exchange_authorization_code(None, loaded)
    assert err.value.error == "invalid_grant"
    assert len(tokens(db_commit)) == 2


# --- refresh grant over `/token` ---


def pair(client: TestClient, url: str, scopes: list[str], scope: str = ALL_SCOPES) -> tuple:
    """A code exchanged: (client_id, refresh token)."""
    cid, code, verifier = code_for(client, url, scopes, scope=scope)
    return cid, token(client, cid, code, verifier).json()["refresh_token"]


def refresh(client: TestClient, cid: str, value: str, scope: str | None = None):
    body = {"grant_type": "refresh_token", "refresh_token": value, "client_id": cid}
    return client.post("/token", data=body | ({"scope": scope} if scope else {}))


def revoked(url: str) -> list[bool]:
    return [row[0] for row in sql(url, "SELECT revoked_at IS NOT NULL FROM oauth_tokens")]


def test_refresh_rotates_in_family(client, db_commit):
    cid, old = pair(client, db_commit, ["tg:read", "tg:write"])
    r = refresh(client, cid, old)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    body = r.json()
    assert body["scope"] == "tg:read tg:write offline_access" and body["expires_in"] == 3600
    assert body["refresh_token"] != old
    rows = tokens(db_commit)
    assert len(rows) == 4 and len({row[6] for row in rows}) == 1  # one family
    assert len({row[7] for row in rows}) == 1  # code_hash carried on
    assert {tuple(row[4]) for row in rows} == {tuple(ALL_SCOPES.split())}
    used = sql(db_commit, "SELECT token_hash FROM oauth_tokens WHERE used_at IS NOT NULL")
    assert used == [(store.digest(old),)]
    assert not any(revoked(db_commit))
    assert refresh(client, cid, body["refresh_token"]).status_code == 200


def test_refresh_grace_once_then_family_revoked(client, db_commit):
    cid, old = pair(client, db_commit, ["tg:read"])
    assert refresh(client, cid, old).status_code == 200
    # Inside grace (a lost response, a parallel refresh): a second new pair, same family.
    r = refresh(client, cid, old)
    assert r.status_code == 200 and r.json()["scope"] == "tg:read offline_access"
    assert sql(db_commit, "SELECT count(*) FROM oauth_tokens WHERE grace_used_at IS NOT NULL") == [
        (1,)
    ]
    assert len(tokens(db_commit)) == 6 and not any(revoked(db_commit))
    # The second grace: the whole family dies, the pairs issued so far too.
    r = refresh(client, cid, old)
    assert r.status_code == 400
    assert r.json() == {
        "error": "invalid_grant",
        "error_description": "refresh token does not exist",
    }
    assert revoked(db_commit) == [True] * 6


def test_refresh_outside_grace_revokes_family(client, db_commit):
    cid, old = pair(client, db_commit, ["tg:read"])
    cid2, other = pair(client, db_commit, ["tg:read"])
    new = refresh(client, cid, old).json()["refresh_token"]
    sql(
        db_commit,
        "UPDATE oauth_tokens SET used_at = now() - interval '11 seconds' WHERE used_at IS NOT NULL",
    )
    assert refresh(client, cid, old).json()["error"] == "invalid_grant"
    assert refresh(client, cid, new).json()["error"] == "invalid_grant"
    state = sql(db_commit, "SELECT client_id, revoked_at IS NOT NULL FROM oauth_tokens")
    assert sorted(state) == sorted([(cid, True)] * 4 + [(cid2, False)] * 2)
    assert refresh(client, cid2, other).status_code == 200


def test_refresh_grace_needs_same_client(client, db_commit):
    cid, old = pair(client, db_commit, ["tg:read"])
    cid2, _ = pair(client, db_commit, ["tg:read"])
    assert refresh(client, cid, old).status_code == 200
    assert refresh(client, cid2, old).json()["error"] == "invalid_grant"
    family = sql(
        db_commit, "SELECT revoked_at IS NOT NULL FROM oauth_tokens WHERE client_id = %s", (cid,)
    )
    assert family == [(True,)] * 4


def test_refresh_unknown_or_expired_is_invalid_grant(client, db_commit):
    cid, old = pair(client, db_commit, ["tg:read"])
    assert refresh(client, cid, "nope").json()["error"] == "invalid_grant"
    sql(db_commit, "UPDATE oauth_tokens SET expires_at = now() - interval '1 second'")
    r = refresh(client, cid, old)
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


def test_refresh_keeps_original_scope_list(client, db_commit):
    """`tg:delete` requested but not granted: the full original list still passes the SDK check
    on every rotation, and only the granted scopes come back."""
    cid, value = pair(client, db_commit, ["tg:read", "tg:write"])
    for _ in range(2):
        r = refresh(client, cid, value, scope=ALL_SCOPES)
        assert r.status_code == 200 and r.json()["scope"] == "tg:read tg:write offline_access"
        value = r.json()["refresh_token"]
    r = refresh(client, cid, value, scope="tg:read")
    assert r.status_code == 200 and r.json()["scope"] == "tg:read"
    body = r.json()
    hashes = [store.digest(body["access_token"]), store.digest(body["refresh_token"])]
    newest = sql(db_commit, "SELECT scopes FROM oauth_tokens WHERE token_hash = ANY(%s)", (hashes,))
    assert newest == [(["tg:read"],), (["tg:read"],)]
    r = refresh(client, cid, body["refresh_token"], scope="tg:read admin")
    assert r.status_code == 400 and r.json()["error"] == "invalid_scope"


# --- access tokens and legacy ---

LEGACY_VALUE = "l" * 32


def load(url: str, value: str):
    """`Provider.load_access_token(value)` on its own pool."""

    async def run():
        async with make_pool(url) as pool:
            return await Provider(lambda: pool).load_access_token(value)

    return asyncio.run(run())


def set_state(url: str, key: str, value) -> None:
    sql(
        url,
        "INSERT INTO state (key, value) VALUES (%s, %s)"
        " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
        (key, Jsonb(value)),
    )


@pytest.fixture
def legacy(monkeypatch):
    monkeypatch.setattr(config, "LEGACY_DIGEST", store.digest(LEGACY_VALUE))


def test_access_token_loaded_from_db(db_commit):
    value = mint_token(db_commit, ["tg:read", "offline_access"])
    loaded = load(db_commit, value)
    assert loaded.token == value and loaded.client_id == "c1" and loaded.subject == "1"
    assert loaded.scopes == ["tg:read", "offline_access"]
    assert loaded.resource == "https://localhost/mcp"
    assert abs(loaded.expires_at - time.time() - 3600) < 10


def test_access_token_every_call_reads_db(db_commit):
    """No cache: a revocation or expiry is seen by the next call."""
    value = mint_token(db_commit, ["tg:read"])
    assert load(db_commit, value) is not None
    sql(db_commit, "UPDATE oauth_tokens SET expires_at = now() - interval '1 second'")
    assert load(db_commit, value) is None
    sql(db_commit, "UPDATE oauth_tokens SET expires_at = now() + interval '1 hour'")
    assert load(db_commit, value) is not None
    sql(db_commit, "UPDATE oauth_tokens SET revoked_at = now()")
    assert load(db_commit, value) is None


def test_refresh_or_unknown_is_not_an_access_token(client, db_commit):
    _, refresh_value = pair(client, db_commit, ["tg:read"])
    assert load(db_commit, refresh_value) is None
    assert load(db_commit, "nope") is None


def test_legacy_digest_from_env():
    assert config.legacy_digest({"MCP_TOKEN": LEGACY_VALUE}) == store.digest(LEGACY_VALUE)
    assert config.legacy_digest({"MCP_TOKEN": LEGACY_VALUE[:31]}) is None
    assert config.legacy_digest({"MCP_TOKEN": ""}) is None
    assert config.legacy_digest({}) is None


def test_legacy_on_by_default(db_commit, legacy):
    loaded = load(db_commit, LEGACY_VALUE)
    assert loaded.client_id == loaded.subject == "legacy"
    assert loaded.scopes == ["tg:read", "tg:write", "tg:delete"]
    assert loaded.resource == "https://localhost/mcp" and loaded.expires_at is None
    assert load(db_commit, LEGACY_VALUE + "x") is None


def test_legacy_off(db_commit, legacy):
    set_state(db_commit, "legacy_enabled", False)
    assert load(db_commit, LEGACY_VALUE) is None


def test_legacy_until(db_commit, legacy):
    set_state(db_commit, "legacy_until", "2999-01-01T00:00:00+00:00")
    assert load(db_commit, LEGACY_VALUE) is not None
    [[past]] = sql(db_commit, "SELECT (now() - interval '1 second')::text")
    set_state(db_commit, "legacy_until", past)
    assert load(db_commit, LEGACY_VALUE) is None


def test_legacy_without_token_env(db_commit, monkeypatch):
    """A short or missing `MCP_TOKEN`: no digest, the value is just an unknown token."""
    monkeypatch.setattr(config, "LEGACY_DIGEST", None)
    assert load(db_commit, LEGACY_VALUE) is None


# --- `/revoke` ---


def revoke(client: TestClient, cid: str, value: str):
    # The SDK `RevocationRequest` requires the `client_secret` field, empty for a public client.
    body = {"token": value, "client_id": cid, "client_secret": ""}
    return client.post("/revoke", data=body)


def code_pair(client: TestClient, url: str) -> tuple:
    """A code exchanged: (client_id, access, refresh)."""
    cid, code, verifier = code_for(client, url, ["tg:read"])
    body = token(client, cid, code, verifier).json()
    return cid, body["access_token"], body["refresh_token"]


def test_revoke_access_revokes_family(client, db_commit):
    cid, access, _ = code_pair(client, db_commit)
    cid2, _, other = code_pair(client, db_commit)
    r = revoke(client, cid, access)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    state = sql(db_commit, "SELECT client_id, revoked_at IS NOT NULL FROM oauth_tokens")
    assert sorted(state) == sorted([(cid, True)] * 2 + [(cid2, False)] * 2)
    assert refresh(client, cid2, other).status_code == 200


def test_revoke_refresh_revokes_rotated_family(client, db_commit):
    cid, _, old = code_pair(client, db_commit)
    assert refresh(client, cid, old).status_code == 200
    # The old refresh inside grace: loaded, then the family is revoked.
    assert revoke(client, cid, old).status_code == 200
    assert revoked(db_commit) == [True] * 4


def test_revoke_old_refresh_outside_grace_revokes_family(client, db_commit):
    cid, _, old = code_pair(client, db_commit)
    new = refresh(client, cid, old).json()
    sql(
        db_commit,
        "UPDATE oauth_tokens SET used_at = now() - interval '11 seconds' WHERE used_at IS NOT NULL",
    )
    assert revoke(client, cid, old).status_code == 200
    assert revoked(db_commit) == [True] * 4
    assert load(db_commit, new["access_token"]) is None


def test_revoke_by_other_client_does_nothing(client, db_commit):
    cid, access, _ = code_pair(client, db_commit)
    cid2, _, _ = code_pair(client, db_commit)
    assert revoke(client, cid2, access).status_code == 200
    assert not any(revoked(db_commit))
    assert load(db_commit, access) is not None


def test_revoke_legacy_or_unknown_does_nothing(client, db_commit, legacy):
    cid, access, _ = code_pair(client, db_commit)
    assert revoke(client, cid, LEGACY_VALUE).status_code == 200
    assert revoke(client, cid, "nope").status_code == 200
    assert not any(revoked(db_commit))
    assert load(db_commit, LEGACY_VALUE) is not None


@pytest.mark.anyio
async def test_revoke_token_skips_legacy(db_commit, legacy):
    async with make_pool(db_commit) as pool:
        provider = Provider(lambda: pool)
        loaded = await provider.load_access_token(LEGACY_VALUE)
        await provider.revoke_token(loaded)
        assert await provider.load_access_token(LEGACY_VALUE) is not None


def test_revoke_without_client_secret_field_is_invalid_request(client, db_commit):
    """SDK 2.3.0: `/revoke` needs a `client_secret` form field even for a public client."""
    cid, access, _ = code_pair(client, db_commit)
    r = client.post("/revoke", data={"token": access, "client_id": cid})
    assert r.status_code == 400 and r.json()["error"] == "invalid_request"
    assert not any(revoked(db_commit))
