"""The full OAuth cycle over HTTP on `oauth_util.make_app`: DCR → `/authorize` → `/login` →
`/consent` → `/token` (PKCE) → `load_access_token` → refresh → `/revoke`."""

import asyncio
from urllib.parse import parse_qsl, urlsplit

import psycopg
import pytest
from cryptography.fernet import Fernet
from starlette.testclient import TestClient

from app.common.db import make_pool
from app.oauth import config, login, secret
from tests.oauth_util import BASE_URL, CALLBACK, make_app, pkce, register
from tests.test_oauth_pages import PASSWORD, TOTP, code_now, csrf_of, set_window, sql
from tests.test_oauth_tokens import load

SAME_ORIGIN = {"Origin": config.PUBLIC_URL, "Sec-Fetch-Site": "same-origin"}
ALL_SCOPES = "tg:read tg:write tg:delete offline_access"


@pytest.fixture
def client(db_commit, monkeypatch):
    """The app with an `OAUTH_KEY`, the owner `owner` of reader 1 and an open login window."""
    monkeypatch.setattr(config, "fernet", Fernet(Fernet.generate_key()))

    async def add_owner() -> None:
        async with await psycopg.AsyncConnection.connect(db_commit) as conn:
            stored = await secret.hash_password(PASSWORD)
            assert await login.add_user(conn, "owner", 1, stored, secret.encrypt(TOTP))

    asyncio.run(add_owner())
    set_window(db_commit, "2999-01-01T00:00:00+00:00")
    app = make_app(make_pool(db_commit))
    with TestClient(app, base_url=BASE_URL, follow_redirects=False) as c:
        yield c


def query_of(location: str) -> dict[str, str]:
    return dict(parse_qsl(urlsplit(location).query))


def browser_code(client: TestClient, cid: str, challenge: str) -> str:
    """The owner's browser: `/authorize` → `/login` → `/consent` (default boxes); the code."""
    params = {
        "client_id": cid,
        "redirect_uri": CALLBACK,
        "response_type": "code",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": "st-flow",
        "scope": ALL_SCOPES,
    }
    r = client.get("/authorize", params=params)
    assert r.status_code == 302
    assert r.headers["location"].startswith(f"{config.PUBLIC_URL}/login?")
    tx = query_of(r.headers["location"])["tx"]

    csrf = csrf_of(client.get("/login", params={"tx": tx}).text)
    form = {"login": "owner", "password": PASSWORD, "code": code_now(), "csrf": csrf}
    r = client.post("/login", data=form, headers=SAME_ORIGIN)
    assert r.status_code == 303 and r.headers["location"] == "/consent"

    r = client.get("/consent")
    assert r.status_code == 200
    # The boxes as the page checks them by default: `tg:delete` stays unchecked.
    form = {"csrf": csrf_of(r.text), "scope": ["tg:read", "tg:write"], "action": "allow"}
    r = client.post("/consent", data=form, headers=SAME_ORIGIN)
    assert r.status_code == 303
    location = r.headers["location"]
    assert location.startswith(CALLBACK + "?")
    back = query_of(location)
    assert back.keys() == {"code", "state"} and back["state"] == "st-flow"
    return back["code"]


def test_full_cycle(client, db_commit):
    # DCR: a public client, no secret.
    r = register(client)
    assert r.status_code == 201
    cid = r.json()["client_id"]
    assert "client_secret" not in r.json()

    verifier, challenge = pkce()
    code = browser_code(client, cid, challenge)
    window = "SELECT value FROM state WHERE key = 'oauth_login_until'"
    assert sql(db_commit, window) == [(None,)]  # consent closed the window

    # Code → tokens with the PKCE verifier.
    exchange = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": CALLBACK,
        "client_id": cid,
        "code_verifier": verifier,
    }
    r = client.post("/token", data=exchange)
    assert r.status_code == 200
    first = r.json()
    assert first["token_type"].lower() == "bearer"
    assert first["scope"] == "tg:read tg:write offline_access" and first["expires_in"] == 3600

    access = load(db_commit, first["access_token"])
    assert access.client_id == cid and access.subject == "1"
    assert access.scopes == ["tg:read", "tg:write", "offline_access"]
    assert access.resource == config.RESOURCE

    # Refresh: a new pair in the same family.
    body = {"grant_type": "refresh_token", "client_id": cid}
    body["refresh_token"] = first["refresh_token"]
    r = client.post("/token", data=body)
    assert r.status_code == 200
    second = r.json()
    assert second["refresh_token"] != first["refresh_token"]
    assert second["access_token"] != first["access_token"]
    assert load(db_commit, second["access_token"]).client_id == cid
    [(families,)] = sql(db_commit, "SELECT count(DISTINCT family_id) FROM oauth_tokens")
    assert families == 1

    # Revoke (the SDK form needs an empty `client_secret`): the whole family dies.
    revoke = {"token": second["refresh_token"], "client_id": cid, "client_secret": ""}
    assert client.post("/revoke", data=revoke).status_code == 200
    rows = sql(db_commit, "SELECT revoked_at IS NOT NULL FROM oauth_tokens")
    assert rows == [(True,)] * 4
    assert load(db_commit, second["access_token"]) is None
    body["refresh_token"] = second["refresh_token"]
    r = client.post("/token", data=body)
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    # The code is one-shot (a replay earlier would have revoked the family too).
    assert client.post("/token", data=exchange).status_code == 400

    # The journal names the login only; no secret in it.
    events = sql(db_commit, "SELECT event, client_id, ok, coalesce(detail, '') FROM oauth_events")
    assert [e[:3] for e in events] == [("login", cid, True)]
    secrets_ = [code, verifier, first["access_token"], first["refresh_token"], PASSWORD]
    assert not any(s in e[3] for s in secrets_ for e in events)
