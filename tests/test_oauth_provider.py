"""OAuth provider (`app/oauth/provider.py`) and config: DCR over the SDK `/register` route."""

from datetime import timedelta
from urllib.parse import parse_qsl, urlsplit

import psycopg
import pytest
from mcp.shared.auth import OAuthClientInformationFull
from psycopg.types.json import Jsonb
from starlette.testclient import TestClient

from app.common.db import make_pool
from app.oauth import config, store
from app.oauth.provider import NAME_MAX, Provider, clean_name
from tests.oauth_util import BASE_URL, CALLBACK, CLAUDE, make_app, register

ALL_SCOPES = "tg:read tg:write tg:delete offline_access"
TOKEN = (
    "INSERT INTO oauth_tokens (token_hash, kind, client_id, subject, scopes, requested_scopes,"
    " resource, family_id, expires_at) VALUES (%s, 'access', %s, '1', '{tg:read}', '{tg:read}',"
    " 'https://localhost/mcp', gen_random_uuid(), now() + %s)"
)


def sql(url: str, query: str, params: tuple = ()) -> list[tuple]:
    with psycopg.connect(url, autocommit=True) as conn:
        cur = conn.execute(query, params)
        return cur.fetchall() if cur.description else []


def set_state(url: str, key: str, value) -> None:
    sql(url, "INSERT INTO state (key, value) VALUES (%s, %s)", (key, Jsonb(value)))


@pytest.fixture
def client(db_commit):
    with TestClient(make_app(make_pool(db_commit)), base_url=BASE_URL) as c:
        yield c


def stored(url: str) -> dict:
    rows = sql(url, "SELECT info FROM oauth_clients")
    assert len(rows) == 1
    return rows[0][0]


# --- config ---


def test_public_url_default_and_no_trailing_slash():
    assert config.public_url({}) == "https://localhost"
    assert config.public_url({"MCP_PUBLIC_URL": ""}) == "https://localhost"
    assert config.public_url({"MCP_PUBLIC_URL": "https://r.example.org/"}) == (
        "https://r.example.org"
    )
    assert config.ISSUER == "https://localhost"
    assert config.RESOURCE == "https://localhost/mcp"


def test_same_resource_like_the_sdk():
    assert config.same_resource("https://localhost/mcp")
    assert config.same_resource("https://localhost/mcp/")
    assert config.same_resource("https://LOCALHOST/mcp")
    assert config.same_resource("https://localhost:443/mcp")
    assert not config.same_resource("https://localhost/mcp2")
    assert not config.same_resource("https://evil.example/mcp")
    assert not config.same_resource("http://localhost/mcp")
    assert not config.same_resource("not a url")


# --- DCR ---


def test_register_claude_ai(client, db_commit):
    r = register(client)
    assert r.status_code == 201
    body = r.json()
    assert "client_secret" not in body
    assert body["scope"] == ALL_SCOPES
    info = stored(db_commit)
    assert info["client_id"] == body["client_id"]
    assert info["redirect_uris"] == [CALLBACK]
    assert info["token_endpoint_auth_method"] == "none"
    assert info["scope"] == ALL_SCOPES
    assert info["client_name"] == "Claude"
    assert sql(db_commit, "SELECT count(*) FROM oauth_events") == [(0,)]


def test_register_claude_com(client, db_commit):
    r = register(client, redirect_uris=["https://claude.com/api/mcp/auth_callback"])
    assert r.status_code == 201
    assert stored(db_commit)["redirect_uris"] == ["https://claude.com/api/mcp/auth_callback"]


@pytest.mark.parametrize(
    "uris",
    [
        ["https://evil.example/api/mcp/auth_callback"],
        ["https://claude.ai/api/mcp/auth_callback/"],
        ["https://claude.ai/api/mcp/auth_callback?x=1"],
        [CALLBACK, "https://claude.com/api/mcp/auth_callback"],
    ],
)
def test_register_refuses_foreign_or_extra_uri(client, db_commit, uris):
    r = register(client, redirect_uris=uris)
    assert r.status_code == 400
    assert r.json()["error"] == "invalid_redirect_uri"
    assert sql(db_commit, "SELECT count(*) FROM oauth_clients") == [(0,)]
    assert sql(db_commit, "SELECT count(*) FROM oauth_events") == [(0,)]


def test_register_uri_list_from_state(client, db_commit):
    set_state(db_commit, "oauth_redirect_uris", ["https://other.example/cb"])
    assert register(client).status_code == 400
    assert register(client, redirect_uris=["https://other.example/cb"]).status_code == 201


@pytest.mark.parametrize(
    ("method", "logged"),
    [
        (None, "client_secret_post"),  # the SDK turns an absent method into this
        ("client_secret_basic", "client_secret_basic"),
    ],
)
def test_register_refuses_secret_methods_with_event(client, db_commit, method, logged):
    r = register(client, token_endpoint_auth_method=method)
    assert r.status_code == 400
    assert r.json()["error"] == "invalid_client_metadata"
    assert "client_secret" not in r.text
    assert sql(db_commit, "SELECT count(*) FROM oauth_clients") == [(0,)]
    events = sql(db_commit, "SELECT event, ok, detail FROM oauth_events")
    assert events == [("register", False, f"auth_method={logged}")]


def test_register_scope_union_and_limit(client, db_commit):
    r = register(client, scope="tg:read custom")
    assert r.status_code == 201
    assert stored(db_commit)["scope"] == "tg:read custom tg:write tg:delete offline_access"
    r = register(client, scope="x" * 480)
    assert r.status_code == 400
    assert r.json()["error"] == "invalid_client_metadata"


def test_register_cleans_name_and_drops_uris(client, db_commit):
    r = register(
        client,
        client_name="‮evil\x00 אname" + "n" * 100,
        logo_uri="https://evil.example/logo.png",
        client_uri="https://evil.example/",
        jwks_uri="https://evil.example/jwks",
    )
    assert r.status_code == 201
    info = stored(db_commit)
    assert info["client_name"] == ("evil name" + "n" * 100)[:NAME_MAX]
    for key in ("logo_uri", "client_uri", "jwks_uri"):
        assert key not in info
        assert r.json().get(key) is None


def test_clean_name():
    assert clean_name(None) is None
    assert clean_name("‏‪ ") is None
    assert clean_name("Claude\t\n") == "Claude"
    assert clean_name("Клод") == "Клод"


def test_register_per_minute(client, db_commit):
    set_state(db_commit, "oauth_register_per_min", 2)
    assert register(client).status_code == 201
    assert register(client).status_code == 201
    r = register(client)
    assert r.status_code == 400
    assert r.json()["error"] == "invalid_client_metadata"


def test_register_overflow_keeps_clients_with_tokens(client, db_commit):
    """At `oauth_clients_max` the oldest client without tokens is evicted; all with tokens →
    refused."""
    set_state(db_commit, "oauth_clients_max", 2)
    first = register(client).json()["client_id"]
    second = register(client).json()["client_id"]
    sql(db_commit, TOKEN, ("h2", second, timedelta(hours=1)))
    third = register(client).json()["client_id"]
    ids = {r[0] for r in sql(db_commit, "SELECT client_id FROM oauth_clients")}
    assert ids == {second, third} and first not in ids
    sql(db_commit, TOKEN, ("h3", third, timedelta(hours=1)))
    r = register(client)
    assert r.status_code == 400
    assert r.json()["error"] == "invalid_client_metadata"
    assert {r[0] for r in sql(db_commit, "SELECT client_id FROM oauth_clients")} == ids


@pytest.mark.anyio
async def test_get_client_round_trip(db_commit):
    info = OAuthClientInformationFull(**CLAUDE, client_id="c1", scope="tg:read")
    async with make_pool(db_commit) as pool:
        provider = Provider(lambda: pool)
        assert await provider.get_client("nope") is None
        await provider.register_client(info)
        got = await provider.get_client("c1")
    assert got == info
    assert [str(u) for u in got.redirect_uris] == [CALLBACK]
    # The SDK `/authorize` scope check passes for every scope the server knows.
    assert got.validate_scope(ALL_SCOPES) == ALL_SCOPES.split()


# --- authorize ---

CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def open_window(url: str) -> None:
    set_state(url, "oauth_login_until", "2999-01-01T00:00:00+00:00")


def authorize(client: TestClient, client_id: str, **params):
    """GET `/authorize` like claude.ai, `params` overriding (None drops a key); no redirects."""
    query = {
        "client_id": client_id,
        "redirect_uri": CALLBACK,
        "response_type": "code",
        "code_challenge": CHALLENGE,
        "code_challenge_method": "S256",
        "state": "st-1",
        "scope": ALL_SCOPES,
        "resource": "https://localhost/mcp",
    }
    query = {k: v for k, v in {**query, **params}.items() if v is not None}
    return client.get("/authorize", params=query, follow_redirects=False)


def pending_rows(url: str) -> list[tuple]:
    return sql(url, "SELECT tx_hash, client_id, params FROM oauth_authz_requests")


def error_of(r) -> dict:
    """The error query of a redirect to the client's callback."""
    assert r.status_code == 302
    location = r.headers["location"]
    assert location.startswith(CALLBACK + "?")
    return dict(parse_qsl(urlsplit(location).query))


def test_authorize_writes_pending_and_redirects_to_login(client, db_commit):
    cid = register(client).json()["client_id"]
    open_window(db_commit)
    r = authorize(client, cid)
    assert r.status_code == 302
    location = r.headers["location"]
    assert location.startswith("https://localhost/login?tx=")
    tx = dict(parse_qsl(urlsplit(location).query))["tx"]
    assert len(tx) >= 43
    [(tx_hash, client_id, params)] = pending_rows(db_commit)
    assert tx_hash == store.digest(tx) and client_id == cid
    assert params == {
        "state": "st-1",
        "scopes": ALL_SCOPES.split(),
        "code_challenge": CHALLENGE,
        "redirect_uri": CALLBACK,
        "redirect_uri_provided_explicitly": True,
        "resource": "https://localhost/mcp",
    }
    ttl = sql(db_commit, "SELECT expires_at - created_at FROM oauth_authz_requests")
    assert ttl == [(timedelta(seconds=300),)]


def test_authorize_closed_window_redirects_denied_no_row(client, db_commit):
    cid = register(client).json()["client_id"]
    assert error_of(authorize(client, cid)) == {
        "error": "access_denied",
        "error_description": "Login is closed. Ask the owner to open it",
        "state": "st-1",
    }
    set_state(db_commit, "oauth_login_until", "2000-01-01T00:00:00+00:00")
    assert error_of(authorize(client, cid))["error"] == "access_denied"
    # A closed window wins over a foreign resource.
    r = authorize(client, cid, resource="https://evil.example/mcp")
    assert error_of(r)["error"] == "access_denied"
    assert pending_rows(db_commit) == []


@pytest.mark.parametrize(
    "resource", ["https://localhost/mcp/", "https://LOCALHOST/mcp", "https://localhost:443/mcp"]
)
def test_authorize_resource_variants_accepted(client, db_commit, resource):
    cid = register(client).json()["client_id"]
    open_window(db_commit)
    assert authorize(client, cid, resource=resource).status_code == 302
    [(_, _, params)] = pending_rows(db_commit)
    assert params["resource"] == "https://localhost/mcp"


def test_authorize_no_resource_is_canonical(client, db_commit):
    cid = register(client).json()["client_id"]
    open_window(db_commit)
    assert authorize(client, cid, resource=None).status_code == 302
    assert pending_rows(db_commit)[0][2]["resource"] == "https://localhost/mcp"


@pytest.mark.parametrize(
    "resource", ["https://evil.example/mcp", "https://localhost/mcp2", "http://localhost/mcp", "x"]
)
def test_authorize_foreign_resource_refused(client, db_commit, resource):
    cid = register(client).json()["client_id"]
    open_window(db_commit)
    assert error_of(authorize(client, cid, resource=resource))["error"] == "invalid_target"
    assert pending_rows(db_commit) == []


def test_authorize_pending_cap(client, db_commit):
    set_state(db_commit, "oauth_pending_max", 2)
    cid = register(client).json()["client_id"]
    open_window(db_commit)
    assert authorize(client, cid).status_code == 302
    assert authorize(client, cid).status_code == 302
    assert error_of(authorize(client, cid))["error"] == "temporarily_unavailable"
    assert len(pending_rows(db_commit)) == 2
    # An expired row frees a place.
    sql(
        db_commit,
        "UPDATE oauth_authz_requests SET expires_at = now() WHERE ctid IN "
        "(SELECT ctid FROM oauth_authz_requests LIMIT 1)",
    )
    assert authorize(client, cid).status_code == 302
    assert len(pending_rows(db_commit)) == 2


def test_authorize_scopes_intersection(client, db_commit):
    cid = register(client, scope="tg:read custom").json()["client_id"]
    open_window(db_commit)
    assert authorize(client, cid, scope="custom tg:write tg:read tg:write").status_code == 302
    assert pending_rows(db_commit)[0][2]["scopes"] == ["tg:write", "tg:read"]


def test_authorize_no_scope_offers_tg_scopes(client, db_commit):
    cid = register(client).json()["client_id"]
    open_window(db_commit)
    assert authorize(client, cid, scope=None).status_code == 302
    assert pending_rows(db_commit)[0][2]["scopes"] == ["tg:read", "tg:write", "tg:delete"]


def test_authorize_unknown_scope_refused_by_sdk(client, db_commit):
    """The SDK checks the client's stored scope before `authorize` (`invalid_scope`)."""
    cid = register(client).json()["client_id"]
    open_window(db_commit)
    assert error_of(authorize(client, cid, scope="tg:read admin"))["error"] == "invalid_scope"
    assert pending_rows(db_commit) == []
