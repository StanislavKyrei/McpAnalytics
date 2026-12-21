"""OAuth pages (`app/oauth/pages.py`): the page frame, GET and POST `/login`, `/consent`."""

import asyncio
import base64
import hashlib
import re
import time
from urllib.parse import parse_qsl, urlsplit

import psycopg
import pytest
from cryptography.fernet import Fernet
from psycopg.types.json import Jsonb
from starlette.testclient import TestClient

from app.common.db import make_pool
from app.oauth import config, login, pages, secret, store
from tests.oauth_util import BASE_URL, CALLBACK, make_app, pkce, register

CSP = re.compile(
    r"default-src 'none'; style-src 'sha256-([A-Za-z0-9+/]{43}=)'; frame-ancestors 'none';"
    r" base-uri 'none'"
)


def sql(url: str, query: str, params: tuple = ()) -> list[tuple]:
    with psycopg.connect(url, autocommit=True) as conn:
        cur = conn.execute(query, params)
        return cur.fetchall() if cur.description else []


def set_window(url: str, until: str | None) -> None:
    sql(
        url,
        "INSERT INTO state (key, value) VALUES ('oauth_login_until', %s)"
        " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
        (Jsonb(until),),
    )


@pytest.fixture
def client(db_commit, monkeypatch):
    monkeypatch.setattr(config, "fernet", Fernet(Fernet.generate_key()))
    with TestClient(make_app(make_pool(db_commit)), base_url=BASE_URL) as c:
        yield c


@pytest.fixture
def tx(client, db_commit) -> str:
    """A live pending row made by `/authorize` in an open window; its `tx`."""
    set_window(db_commit, "2999-01-01T00:00:00+00:00")
    cid = register(client).json()["client_id"]
    query = {
        "client_id": cid,
        "redirect_uri": CALLBACK,
        "response_type": "code",
        "code_challenge": pkce()[1],
        "code_challenge_method": "S256",
        "state": "st-1",
    }
    r = client.get("/authorize", params=query, follow_redirects=False)
    location = r.headers["location"]
    assert location.startswith(f"{config.PUBLIC_URL}/login?")
    return dict(parse_qsl(urlsplit(location).query))["tx"]


def csrf_of(text: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', text).group(1)


def assert_headers(r) -> None:
    assert r.headers["referrer-policy"] == "same-origin"
    assert CSP.fullmatch(r.headers["content-security-policy"])
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cache-control"] == "no-store"


def test_login_get_renders_form_with_headers(client, tx):
    r = client.get("/login", params={"tx": tx})
    assert r.status_code == 200
    assert r.headers["content-type"] == "text/html; charset=utf-8"
    assert_headers(r)
    assert '<form method="post" action="/login">' in r.text
    for name in ("login", "password", "code", "csrf"):
        assert f'name="{name}"' in r.text
    assert "Вход в tg-reader" in r.text


def test_csp_hash_matches_the_one_inline_style(client, tx):
    r = client.get("/login", params={"tx": tx})
    styles = re.findall(r"<style>(.*?)</style>", r.text, re.S)
    assert len(styles) == 1
    sha = base64.b64encode(hashlib.sha256(styles[0].encode()).digest()).decode()
    assert CSP.fullmatch(r.headers["content-security-policy"]).group(1) == sha
    assert "<script" not in r.text and "style=" not in r.text


def test_login_get_sets_tx_cookie(client, tx):
    r = client.get("/login", params={"tx": tx})
    cookie = r.headers["set-cookie"]
    attrs = [a.strip().lower() for a in cookie.split(";")]
    assert attrs[0] == f"{pages.COOKIE}={tx}".lower()
    assert {"secure", "httponly", "samesite=strict", "path=/"} <= set(attrs)
    assert not any(a.startswith("domain") for a in attrs)
    assert client.cookies[pages.COOKIE] == tx


def test_login_get_stores_only_csrf_digest_and_renews_it(client, db_commit, tx):
    first = csrf_of(client.get("/login", params={"tx": tx}).text)
    assert len(first) >= 43
    [(stored,)] = sql(db_commit, "SELECT csrf_hash FROM oauth_authz_requests")
    assert stored == store.digest(first)
    second = csrf_of(client.get("/login", params={"tx": tx}).text)
    assert second != first
    [(stored,)] = sql(db_commit, "SELECT csrf_hash FROM oauth_authz_requests")
    assert stored == store.digest(second)


def test_escape():
    assert pages.esc("\"><script>&'") == "&quot;&gt;&lt;script&gt;&amp;&#x27;"
    r = pages.page("<b>", "")
    assert "<title>&lt;b&gt;</title>" in r.body.decode()


def assert_404(r) -> None:
    assert r.status_code == 404
    assert_headers(r)
    assert "set-cookie" not in r.headers


def test_404_window_closed(client, db_commit, tx):
    set_window(db_commit, None)
    assert_404(client.get("/login", params={"tx": tx}))
    set_window(db_commit, "2000-01-01T00:00:00+00:00")
    assert_404(client.get("/login", params={"tx": tx}))
    [(csrf,)] = sql(db_commit, "SELECT csrf_hash FROM oauth_authz_requests")
    assert csrf is None


def test_404_without_key(client, db_commit, tx, monkeypatch):
    monkeypatch.setattr(config, "fernet", None)
    assert_404(client.get("/login", params={"tx": tx}))
    [(csrf,)] = sql(db_commit, "SELECT csrf_hash FROM oauth_authz_requests")
    assert csrf is None


def test_404_without_live_pending(client, db_commit, tx):
    assert_404(client.get("/login"))
    assert_404(client.get("/login", params={"tx": ""}))
    assert_404(client.get("/login", params={"tx": "unknown"}))
    sql(db_commit, "UPDATE oauth_authz_requests SET expires_at = now()")
    assert_404(client.get("/login", params={"tx": tx}))


# --- POST /login ---

PASSWORD = "correct horse battery staple"
TOTP = b"12345678901234567890"
EVENTS = "SELECT event, client_id, ok, detail, ip FROM oauth_events"
LOGIN_OK = "SELECT login_ok_at IS NOT NULL FROM oauth_authz_requests"
ATTEMPTS = "SELECT key, count, fails FROM login_attempts ORDER BY key"


@pytest.fixture
def user(client, db_commit) -> None:
    """The owner `owner` (reader 1) with `PASSWORD` and the TOTP secret `TOTP`."""

    async def run() -> None:
        async with await psycopg.AsyncConnection.connect(db_commit) as conn:
            stored = await secret.hash_password(PASSWORD)
            assert await login.add_user(conn, "owner", 1, stored, secret.encrypt(TOTP))

    asyncio.run(run())


def code_now() -> str:
    return secret.totp_code(TOTP, int(time.time() // secret.TOTP_STEP_S))


def post_login(client, tx, headers=None, **fields):
    """GET `/login` (cookie, CSRF), then POST the form with the right data, `fields` overriding;
    `headers` default to a same-origin browser POST."""
    csrf = csrf_of(client.get("/login", params={"tx": tx}).text)
    data = {"login": "owner", "password": PASSWORD, "code": code_now(), "csrf": csrf, **fields}
    if headers is None:
        headers = {"Origin": config.PUBLIC_URL, "Sec-Fetch-Site": "same-origin"}
    return client.post("/login", data=data, headers=headers, follow_redirects=False)


def assert_failed(r) -> None:
    assert r.status_code == 400
    assert_headers(r)
    assert "Вход не удался" in r.text
    assert "set-cookie" not in r.headers


def test_login_post_ok_redirects_to_consent(client, db_commit, tx, user):
    r = post_login(client, tx)
    assert r.status_code == 303
    assert r.headers["location"] == "/consent"
    assert_headers(r)
    assert sql(db_commit, LOGIN_OK) == [(True,)]
    assert sql(db_commit, "SELECT subject FROM oauth_authz_requests") == [("1",)]
    [(cid,)] = sql(db_commit, "SELECT client_id FROM oauth_clients")
    assert sql(db_commit, EVENTS) == [("login", cid, True, None, "testclient")]
    assert sql(db_commit, ATTEMPTS) == [("global", 1, 0), ("unknown", 1, 0)]


def test_login_post_without_sec_fetch_site_ok(client, db_commit, tx, user):
    r = post_login(client, tx, headers={"Origin": config.PUBLIC_URL})
    assert r.status_code == 303
    assert sql(db_commit, LOGIN_OK) == [(True,)]


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "null"},
        {},
        {"Origin": "https://evil.example"},
        {"Origin": f"{config.PUBLIC_URL}/"},
        {"Origin": config.PUBLIC_URL, "Sec-Fetch-Site": "cross-site"},
        {"Origin": config.PUBLIC_URL, "Sec-Fetch-Site": "same-site"},
    ],
)
def test_login_post_foreign_origin_refused_but_counted(client, db_commit, tx, user, headers):
    assert_failed(post_login(client, tx, headers=headers))
    assert sql(db_commit, LOGIN_OK) == [(False,)]
    assert sql(db_commit, EVENTS) == []
    assert sql(db_commit, ATTEMPTS) == [("global", 1, 1), ("unknown", 1, 1)]


def test_login_post_wrong_totp_or_password_one_answer(client, db_commit, tx, user):
    wrong_code = post_login(client, tx, code="000000" if code_now() != "000000" else "111111")
    assert_failed(wrong_code)
    sql(db_commit, "UPDATE login_attempts SET next_at = NULL")
    wrong_password = post_login(client, tx, password="wrong")
    sql(db_commit, "UPDATE login_attempts SET next_at = NULL")
    unknown_login = post_login(client, tx, login="nobody")
    assert wrong_password.text == wrong_code.text == unknown_login.text
    assert wrong_password.status_code == unknown_login.status_code == 400
    assert sql(db_commit, LOGIN_OK) == [(False,)]
    [(cid,)] = sql(db_commit, "SELECT client_id FROM oauth_clients")
    assert sql(db_commit, EVENTS) == [("login", cid, False, None, "testclient")] * 3


def test_login_post_limit_refuses_before_check(client, db_commit, tx, user):
    """Within the delay after a failure even the right data is refused, nothing checked."""
    assert_failed(post_login(client, tx, password="wrong"))
    assert_failed(post_login(client, tx))
    assert sql(db_commit, LOGIN_OK) == [(False,)]
    assert [ok for _, _, ok, _, _ in sql(db_commit, EVENTS)] == [False]
    assert sql(db_commit, ATTEMPTS) == [("global", 1, 1), ("unknown", 1, 1)]


def test_login_post_wrong_csrf_refused(client, db_commit, tx, user):
    assert_failed(post_login(client, tx, csrf="forged"))
    sql(db_commit, "UPDATE login_attempts SET next_at = NULL")
    sql(db_commit, "UPDATE oauth_authz_requests SET csrf_hash = NULL")
    data = {"login": "owner", "password": PASSWORD, "code": code_now(), "csrf": ""}
    headers = {"Origin": config.PUBLIC_URL}
    assert_failed(client.post("/login", data=data, headers=headers, follow_redirects=False))
    assert sql(db_commit, LOGIN_OK) == [(False,)]
    assert sql(db_commit, EVENTS) == []


def test_login_post_404_without_cookie_window_pending_or_key(
    client, db_commit, tx, user, monkeypatch
):
    """A closed window: 404 before the limit check, nothing counted (a stranger cannot use up
    the owner's attempts). Open: counted, then 404 without a cookie or a live pending; nothing
    else written, no event."""
    client.get("/login", params={"tx": tx})
    data = {"login": "owner", "password": PASSWORD, "code": code_now()}

    def post():
        sql(db_commit, "UPDATE login_attempts SET next_at = NULL")
        return client.post("/login", data=data, headers={"Origin": config.PUBLIC_URL})

    set_window(db_commit, "2000-01-01T00:00:00+00:00")
    assert_404(post())
    assert sql(db_commit, ATTEMPTS) == []
    set_window(db_commit, "2999-01-01T00:00:00+00:00")
    client.cookies.clear()
    assert_404(post())
    client.cookies.set(pages.COOKIE, tx)
    sql(db_commit, "UPDATE oauth_authz_requests SET expires_at = now()")
    assert_404(post())
    assert sql(db_commit, ATTEMPTS) == [("global", 2, 2), ("unknown", 2, 2)]
    monkeypatch.setattr(config, "fernet", None)
    assert_404(post())
    assert sql(db_commit, ATTEMPTS) == [("global", 2, 2), ("unknown", 2, 2)]
    assert sql(db_commit, LOGIN_OK) == [(False,)]
    assert sql(db_commit, EVENTS) == []


# --- GET / POST /consent ---

PENDING_LIVE = "SELECT count(*) FROM oauth_authz_requests WHERE expires_at > now()"
WINDOW = "SELECT value FROM state WHERE key = 'oauth_login_until'"
CODES = "SELECT client_id, scopes, requested_scopes, redirect_uri FROM oauth_codes"


@pytest.fixture
def logged_in(client, tx, user) -> str:
    """The `tx` after a successful POST `/login` (cookie set, `login_ok_at` on the row)."""
    assert post_login(client, tx).status_code == 303
    return tx


def consent_csrf(client) -> str:
    r = client.get("/consent")
    assert r.status_code == 200
    return csrf_of(r.text)


def post_consent(client, headers=None, **fields):
    """GET `/consent` (new CSRF), then POST the form, `fields` overriding; same-origin headers."""
    data = {"csrf": consent_csrf(client), "action": "allow", **fields}
    if headers is None:
        headers = {"Origin": config.PUBLIC_URL, "Sec-Fetch-Site": "same-origin"}
    return client.post("/consent", data=data, headers=headers, follow_redirects=False)


def test_consent_get_shows_client_ages_and_boxes(client, db_commit, logged_in):
    evil = {
        "client_name": "<b>Claude</b>",
        "logo_uri": "https://evil.example/logo.png",
        "client_uri": "https://evil.example/",
    }
    sql(
        db_commit,
        "UPDATE oauth_clients SET created_at = now() - interval '125 seconds', info = info || %s",
        (Jsonb(evil),),
    )
    sql(db_commit, "UPDATE oauth_authz_requests SET created_at = now() - interval '65 seconds'")
    [(cid,)] = sql(db_commit, "SELECT client_id FROM oauth_clients")
    r = client.get("/consent")
    assert r.status_code == 200
    assert_headers(r)
    assert "set-cookie" not in r.headers
    assert "Вы добавляете коннектор прямо сейчас?" in r.text
    assert "&lt;b&gt;Claude&lt;/b&gt;" in r.text and "<b>Claude" not in r.text
    assert "evil.example" not in r.text
    assert f"id …{cid[-6:]}<" in r.text and cid not in r.text
    assert re.search(r"Зарегистрирован 2 мин [5-9] с назад", r.text)
    assert re.search(r"Запрос создан 1 мин [5-9] с назад", r.text)
    assert '<form method="post" action="/consent">' in r.text
    boxes = re.findall(r'<input type="checkbox" name="scope" value="([^"]+)"( checked)?>', r.text)
    assert boxes == [("tg:read", " checked"), ("tg:write", " checked"), ("tg:delete", "")]
    assert "offline_access" not in r.text


def test_age():
    assert pages.age(0) == "0 с"
    assert pages.age(59) == "59 с"
    assert pages.age(3725) == "62 мин 5 с"


def test_consent_get_rotates_csrf(client, db_commit, logged_in):
    login_csrf = csrf_of(client.get("/login", params={"tx": logged_in}).text)
    csrf = consent_csrf(client)
    assert csrf != login_csrf
    [(stored,)] = sql(db_commit, "SELECT csrf_hash FROM oauth_authz_requests")
    assert stored == store.digest(csrf)
    # The login form's CSRF no longer passes the consent POST.
    data = {"csrf": login_csrf, "action": "allow"}
    r = client.post("/consent", data=data, headers={"Origin": config.PUBLIC_URL})
    assert r.status_code == 400
    assert sql(db_commit, PENDING_LIVE) == [(1,)]


def test_consent_get_404(client, db_commit, tx, user, monkeypatch):
    client.get("/login", params={"tx": tx})
    assert_404(client.get("/consent"))  # cookie set, not logged in
    assert post_login(client, tx).status_code == 303
    set_window(db_commit, "2000-01-01T00:00:00+00:00")
    assert_404(client.get("/consent"))
    set_window(db_commit, "2999-01-01T00:00:00+00:00")
    monkeypatch.setattr(config, "fernet", None)
    assert_404(client.get("/consent"))
    monkeypatch.setattr(config, "fernet", Fernet(Fernet.generate_key()))
    client.cookies.clear()
    assert_404(client.get("/consent"))
    client.cookies.set(pages.COOKIE, tx)
    assert client.get("/consent").status_code == 200


def test_consent_post_allow_grants_closes_window_once(client, db_commit, logged_in):
    r = post_consent(client, scope=["tg:delete", "tg:read", "offline_access", "bogus"])
    assert r.status_code == 303
    assert_headers(r)
    location = urlsplit(r.headers["location"])
    assert f"{location.scheme}://{location.netloc}{location.path}" == CALLBACK
    query = dict(parse_qsl(location.query))
    assert query.keys() == {"code", "state"} and query["state"] == "st-1"
    [(cid,)] = sql(db_commit, "SELECT client_id FROM oauth_clients")
    all_tg = ["tg:read", "tg:write", "tg:delete"]
    assert sql(db_commit, CODES) == [(cid, ["tg:read", "tg:delete"], all_tg, CALLBACK)]
    [(code_hash,)] = sql(db_commit, "SELECT code_hash FROM oauth_codes")
    assert code_hash == store.digest(query["code"])
    assert sql(db_commit, WINDOW) == [(None,)]
    assert sql(db_commit, PENDING_LIVE) == [(0,)]
    # Second POST: the window is closed and the row consumed.
    data = {"csrf": "x", "action": "allow"}
    assert_404(client.post("/consent", data=data, headers={"Origin": config.PUBLIC_URL}))
    set_window(db_commit, "2999-01-01T00:00:00+00:00")
    assert_404(client.post("/consent", data=data, headers={"Origin": config.PUBLIC_URL}))
    assert_404(client.get("/consent"))
    assert len(sql(db_commit, CODES)) == 1


def test_consent_post_cancel_denies(client, db_commit, logged_in):
    r = post_consent(client, action="deny", scope=["tg:read"])
    assert r.status_code == 303
    assert r.headers["location"] == f"{CALLBACK}?error=access_denied&state=st-1"
    assert sql(db_commit, CODES) == []
    assert sql(db_commit, PENDING_LIVE) == [(0,)]
    assert sql(db_commit, WINDOW) == [("2999-01-01T00:00:00+00:00",)]
    assert_404(client.get("/consent"))


@pytest.mark.parametrize("scope", [[], ["offline_access", "bogus"]])
def test_consent_post_allow_without_tg_scope_denies(client, db_commit, logged_in, scope):
    """«Разрешить» with no requested `tg:*` checked is a cancel: no code, the window stays."""
    r = post_consent(client, scope=scope)
    assert r.status_code == 303
    assert r.headers["location"] == f"{CALLBACK}?error=access_denied&state=st-1"
    assert sql(db_commit, CODES) == []
    assert sql(db_commit, PENDING_LIVE) == [(0,)]
    assert sql(db_commit, WINDOW) == [("2999-01-01T00:00:00+00:00",)]


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "null"},
        {},
        {"Origin": "https://evil.example"},
        {"Origin": config.PUBLIC_URL, "Sec-Fetch-Site": "cross-site"},
    ],
)
def test_consent_post_foreign_origin_refused(client, db_commit, logged_in, headers):
    r = post_consent(client, headers=headers)
    assert r.status_code == 400
    assert_headers(r)
    assert "Подтверждение не удалось" in r.text
    assert sql(db_commit, PENDING_LIVE) == [(1,)]
    assert sql(db_commit, CODES) == []
    assert post_consent(client).status_code == 303


def test_consent_post_wrong_csrf_refused(client, db_commit, logged_in):
    consent_csrf(client)
    for csrf in ("forged", ""):
        data = {"csrf": csrf, "action": "allow"}
        r = client.post("/consent", data=data, headers={"Origin": config.PUBLIC_URL})
        assert r.status_code == 400
    assert sql(db_commit, PENDING_LIVE) == [(1,)]
    assert sql(db_commit, CODES) == []


def test_consent_post_404_without_login_cookie_window_or_key(
    client, db_commit, tx, user, monkeypatch
):
    csrf = csrf_of(client.get("/login", params={"tx": tx}).text)
    data = {"csrf": csrf, "action": "allow"}

    def post():
        return client.post("/consent", data=data, headers={"Origin": config.PUBLIC_URL})

    assert_404(post())  # not logged in
    sql(db_commit, "UPDATE oauth_authz_requests SET login_ok_at = now()")
    client.cookies.clear()
    assert_404(post())
    client.cookies.set(pages.COOKIE, tx)
    set_window(db_commit, "2000-01-01T00:00:00+00:00")
    assert_404(post())
    set_window(db_commit, "2999-01-01T00:00:00+00:00")
    monkeypatch.setattr(config, "fernet", None)
    assert_404(post())
    assert sql(db_commit, PENDING_LIVE) == [(1,)]
    assert sql(db_commit, CODES) == []
