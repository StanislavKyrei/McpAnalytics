"""`app/cli/oauth.py` (`ops/oauth.sh`): owner create / reset, login window, limit reset, legacy
switch, one transaction per command, errors (`docs/architecture/oauth.md` «ops»)."""

import base64
import io
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import pytest
from cryptography.fernet import Fernet

from app.cli import oauth as cli
from app.cli.oauth import Refused, run
from app.common.dates import show
from app.common.db import connect
from app.common.state import get_state, set_state
from app.oauth import config, login, secret, store

pytestmark = pytest.mark.anyio

KEY = "q0Z3Yx8cVJm1t2N_4bWk-7aLpR9sEoHuGdIfKjMnXyA="
PASSWORD = "correct horse battery staple"
NEW_PASSWORD = "another long password here"
IP = "203.0.113.7"
TZ = ZoneInfo("Asia/Tbilisi")
SECRET = "SECRETPASSWORD"
USER = "SELECT login, reader_id, password_hash, totp_secret, last_totp_step, reset_at FROM users"


@pytest.fixture
def fernet(monkeypatch):
    monkeypatch.setattr(config, "fernet", Fernet(KEY))


def stdin(text: str = PASSWORD) -> io.StringIO:
    return io.StringIO(text + "\n")


async def user_row(db) -> tuple | None:
    return await (await db.execute(USER)).fetchone()


def totp_of(lines: list[str]) -> bytes:
    """The TOTP secret printed by `user-create` / `user-reset` (URI and base32 agree)."""
    uri = next(line for line in lines if line.startswith("otpauth://"))
    b32 = parse_qs(urlparse(uri).query)["secret"][0]
    assert f"secret (base32): {b32}" in lines
    return base64.b32decode(b32 + "=" * (-len(b32) % 8))


def code(totp: bytes) -> str:
    return secret.totp_code(totp, int(time.time() // secret.TOTP_STEP_S))


async def test_user_create_stores_hash_and_encrypted_totp(db, fernet):
    lines = await cli.user_create(db, "owner", stdin())
    assert lines[0] == "OK: user owner created for reader 1"
    assert any(line.startswith("otpauth://totp/tg-reader:owner?") for line in lines)
    assert PASSWORD not in "\n".join(lines)
    totp = totp_of(lines)
    name, reader, stored, token, _, reset_at = await user_row(db)
    assert (name, reader, reset_at) == ("owner", 1, None)
    assert stored.startswith("scrypt$") and PASSWORD not in stored
    assert totp not in bytes(token) and secret.decrypt(token) == totp
    assert await login.check_login(db, "owner", PASSWORD, code(totp), IP) == "1"


async def test_user_create_refusals(db, fernet):
    with pytest.raises(Refused, match="login must be"):
        await cli.user_create(db, "own er", stdin())
    with pytest.raises(Refused, match="shorter than 16"):
        await cli.user_create(db, "owner", stdin("x" * 15))
    with pytest.raises(Refused, match="shorter than 16"):
        await cli.user_create(db, "owner", io.StringIO(""))
    assert await user_row(db) is None
    await cli.user_create(db, "owner", stdin())
    for name in ("owner", "other"):  # the login or reader 1 taken
        with pytest.raises(Refused, match="has a user already. Use user-reset"):
            await cli.user_create(db, name, stdin())


async def test_no_key_refuses_before_reading_the_password(db, monkeypatch):
    monkeypatch.setattr(config, "fernet", None)
    src = stdin()
    for call in (cli.user_create(db, "owner", src), cli.user_reset(db, src)):
        with pytest.raises(Refused, match="OAUTH_KEY missing or invalid"):
            await call
    assert src.tell() == 0
    assert await user_row(db) is None


async def test_password_from_tty_typed_twice(monkeypatch):
    tty = io.StringIO()
    tty.isatty = lambda: True
    typed = iter([PASSWORD, PASSWORD, PASSWORD, "something else entirely"])
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: next(typed))
    assert cli.read_password(tty) == PASSWORD
    with pytest.raises(Refused, match="passwords differ"):
        cli.read_password(tty)


async def test_user_reset_keeps_step_and_tokens(db, fernet):
    with pytest.raises(Refused, match="has no user. Use user-create"):
        await cli.user_reset(db, stdin())
    old = totp_of(await cli.user_create(db, "owner", stdin()))
    assert await login.check_login(db, "owner", PASSWORD, code(old), IP) == "1"
    step = (await user_row(db))[4]
    await db.execute(
        "INSERT INTO oauth_clients (client_id, info) VALUES ('c1', '{}');"
        "INSERT INTO oauth_tokens (token_hash, kind, client_id, subject, scopes,"
        " requested_scopes, resource, family_id, expires_at) VALUES ('h', 'access', 'c1', '1',"
        " '{}', '{}', 'r', gen_random_uuid(), now() + interval '1 hour')"
    )
    lines = await cli.user_reset(db, stdin(NEW_PASSWORD))
    assert lines[0] == "OK: user owner reset: new password and TOTP secret"
    assert lines[-1].startswith("Tokens stay valid: run ops/oauth.sh revoke-all")
    new = totp_of(lines)
    assert new != old and NEW_PASSWORD not in "\n".join(lines)
    _, _, _, token, last_step, reset_at = await user_row(db)
    assert secret.decrypt(token) == new and last_step == step and reset_at is not None
    tokens = "SELECT count(*) FROM oauth_tokens WHERE revoked_at IS NULL"
    assert (await (await db.execute(tokens)).fetchone())[0] == 1
    assert await secret.check_password(PASSWORD, (await user_row(db))[2]) is False
    assert await secret.check_password(NEW_PASSWORD, (await user_row(db))[2]) is True


async def test_open_close_window(db):
    lines = await cli.open_window(db, None)  # default `oauth_login_open_min` = 10
    assert await store.login_open(db)
    until = datetime.fromisoformat(await get_state(db, "oauth_login_until"))
    left = until - datetime.now(UTC)
    assert timedelta(minutes=9) < left <= timedelta(minutes=10)
    assert lines == [
        f"OK: login window open for 10 min, until {show(until, TZ)} (Asia/Tbilisi);"
        " a successful consent or ops/oauth.sh close closes it"
    ]
    assert (await cli.open_window(db, 60))[0].startswith("OK: login window open for 60 min")
    for minutes in (0, 61):
        with pytest.raises(Refused, match=r"minutes must be 1\.\.60"):
            await cli.open_window(db, minutes)
    await set_state(db, "oauth_login_open_max_min", 90)
    assert (await cli.open_window(db, 61))[0].startswith("OK: login window open for 61 min")
    assert await cli.close_window(db) == ["OK: login window closed"]
    assert not await store.login_open(db)


async def test_unlock_resets_limits(db):
    await set_state(db, "login_delay_s", 60)
    assert await login.count_attempt(db, IP)
    assert not await login.count_attempt(db, IP)  # the delay runs
    assert await cli.unlock(db) == ["OK: login limits reset, 2 rows deleted"]
    assert await login.count_attempt(db, IP)


async def test_legacy_switch(db):
    assert await cli.legacy(db, "off", None) == ["OK: legacy secrets refused"]
    assert (await get_state(db, "legacy_enabled"), await get_state(db, "legacy_until")) == (
        False,
        None,
    )
    lines = await cli.legacy(db, "until", "2099-01-15")
    assert lines == ["OK: legacy secrets accepted until 2099-01-15 00:00 (Asia/Tbilisi)"]
    until = await get_state(db, "legacy_until")
    assert until == "2099-01-14T20:00:00+00:00"  # local midnight, ISO UTC with offset
    assert await get_state(db, "legacy_enabled") is True
    assert (await (await db.execute(store.IS_FUTURE, (until,))).fetchone())[0]
    assert await cli.legacy(db, "on", None) == ["OK: legacy secrets accepted, no end date"]
    assert (await get_state(db, "legacy_enabled"), await get_state(db, "legacy_until")) == (
        True,
        None,
    )


async def test_legacy_refusals(db):
    for mode, date in (("until", None), ("on", "2099-01-15"), ("off", "2099-01-15")):
        with pytest.raises(Refused, match="only legacy until takes a date"):
            await cli.legacy(db, mode, date)
    with pytest.raises(Refused, match="not in the future"):
        await cli.legacy(db, "until", "2020-01-01")
    assert await get_state(db, "legacy_until") is None


async def test_run_commits_and_reports_errors(db_commit, fernet):
    lines: list[str] = []
    assert await run(["user-create", "owner"], db_commit, lines.append, stdin()) == 0
    totp = totp_of(lines)
    assert await run(["open", "5"], db_commit, lines.append) == 0
    async with await connect(db_commit) as conn:
        assert await store.login_open(conn)
        assert secret.decrypt((await user_row(conn))[3]) == totp
    lines.clear()
    assert await run(["user-create", "other"], db_commit, lines.append, stdin()) == 1
    assert lines == ["ERROR: reader 1 or this login has a user already. Use user-reset"]
    lines.clear()
    assert await run(["legacy", "until", "15.01.2099"], db_commit, lines.append) == 1
    assert lines[0].startswith("ERROR bad_args: date is not a date")
    with pytest.raises(SystemExit):
        await run(["open", "ten"], db_commit, lines.append)
    with pytest.raises(SystemExit):
        await run(["legacy", "maybe"], db_commit, lines.append)


def test_main_prints_class_name_only(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["oauth", "close"])
    monkeypatch.setenv("DATABASE_URL", f"postgresql://u:{SECRET}@/x?host=/nonexistent")
    assert cli.main() == 1
    out = capsys.readouterr().out
    assert out.startswith("ERROR: oauth command failed (")
    assert SECRET not in out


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
    "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
    "redirect_uri_provided_explicitly": True,
}


def no_secret(lines: list[str], *values: str) -> None:
    """Neither a value nor its full hash is in the output."""
    text = "\n".join(lines)
    for value in values:
        assert value not in text and store.digest(value) not in text


async def test_clients_and_tokens_show_prefixes_only(db, monkeypatch):
    assert await cli.clients(db) == ["Clients: 0 (times Asia/Tbilisi)"]
    assert await cli.tokens(db) == ["Unexpired tokens: 0 (hash prefixes, times Asia/Tbilisi)"]
    await store.add_client(db, "c1", {"client_name": "Claude"})
    await store.add_client(db, "c2", {})
    old = await store.add_pair(db, "access-1", "refresh-1", GRANT)
    await store.add_pair(db, "access-2", "refresh-2", GRANT)
    await store.revoke_family(db, old["family_id"])
    lines = await cli.clients(db)
    assert lines[0] == "Clients: 2 (times Asia/Tbilisi)"
    assert any(line.startswith("c1  Claude  registered ") for line in lines)
    assert lines[1].endswith("live tokens 2") or lines[2].endswith("live tokens 2")
    assert any(line.startswith("c2  -  registered ") for line in lines)
    lines = await cli.tokens(db)
    assert lines[0] == "Unexpired tokens: 4 (hash prefixes, times Asia/Tbilisi)"
    for value, state in (("access-1", "revoked"), ("refresh-2", "live")):
        line = next(x for x in lines if x.startswith(store.digest(value)[:8] + "  "))
        assert "client c1  subject 1  " + state in line and line.endswith("scopes tg:read")
    no_secret(lines, "access-1", "refresh-1", "access-2", "refresh-2")
    monkeypatch.setattr(cli, "ROWS", 1)
    assert (await cli.tokens(db))[-1] == "... 3 more not shown"
    assert len(await cli.clients(db)) == 3


async def test_events_report(db):
    assert await cli.events(db) == [
        "Recent events (newest 50, times Asia/Tbilisi):",
        "none",
        "Failures in 24 h: none",
        "Login failures since the last success (login_attempts):",
        "none",
        "Refused registrations:",
        "none",
    ]
    await db.execute(
        "INSERT INTO oauth_events (at, event, ok)"
        " VALUES (now() - interval '25 hours', 'login', false)"
    )
    await store.event(db, "register", "c9", False, "auth_method=client_secret_post\x1b[2J", IP)
    await store.event(db, "register", "c8", False, "auth_method=client_secret_post\x1b[2J")
    await store.event(db, "consent", "c1", True)
    await set_state(db, "login_delay_s", 60)
    assert await login.count_attempt(db, IP)
    lines = await cli.events(db)
    text = "\n".join(lines)
    assert "\x1b" not in text
    events = lines[1:5]
    assert events[0].endswith("  consent  ok  client c1")
    assert events[1].endswith("  register  FAIL  client c8  auth_method=client_secret_post?[2J")
    assert events[2].endswith(
        f"  register  FAIL  client c9  ip {IP}  auth_method=client_secret_post?[2J"
    )
    assert events[3].endswith("  login  FAIL")
    assert "Failures in 24 h: register 2" in lines
    keys = lines[lines.index("Login failures since the last success (login_attempts):") + 1 :]
    assert keys[0].startswith(f"{IP} 1, next login after ")
    assert keys[1].startswith("global 1, next login after ")
    assert lines[-1].startswith("auth_method=client_secret_post?[2J  count 2, last ")


async def test_revoke_all_ends_tokens_codes_pending(db):
    await store.add_client(db, "c1", {})
    await store.add_pair(db, "access-1", "refresh-1", GRANT)
    await store.add_code(db, "code-1", CODE_GRANT)
    await store.add_pending(db, "tx-1", "c1", {"state": "s"})
    assert await cli.revoke_all(db) == [
        "OK: 2 tokens revoked, unused codes burnt, pending logins ended"
    ]
    assert await store.get_token(db, "access-1", "access") is None
    assert await store.use_code(db, "code-1") is None
    assert await store.get_pending(db, "tx-1") is None
    assert (await cli.revoke_all(db))[0].startswith("OK: 0 tokens revoked")


async def test_after_restore(db, fernet):
    await store.add_client(db, "c1", {})
    await store.add_pair(db, "access-1", "refresh-1", GRANT)
    await cli.open_window(db, 5)
    await cli.legacy(db, "until", "2099-01-15")
    assert await cli.after_restore(db) == [
        "OK: 2 tokens revoked, unused codes burnt, pending logins ended",
        "OK: login window closed",
        "Legacy secrets: accepted until 2099-01-15 00:00 (Asia/Tbilisi)",
        "Last user reset: no user. Run ops/oauth.sh user-create <login>",
    ]
    assert not await store.login_open(db)
    await set_state(db, "legacy_until", "2020-01-01T00:00:00+00:00")
    await cli.user_create(db, "owner", stdin())
    lines = await cli.after_restore(db)
    assert lines[2:] == [
        "Legacy secrets: refused since 2020-01-01 04:00 (Asia/Tbilisi)",
        "Last user reset: never",
        "Password or TOTP reset after this backup? Run ops/oauth.sh user-reset",
    ]
    await cli.legacy(db, "off", None)
    await db.execute("UPDATE users SET reset_at = '2026-12-20T10:00:00+00:00'")
    lines = await cli.after_restore(db)
    assert lines[2:4] == [
        "Legacy secrets: refused",
        "Last user reset: 2026-12-20 14:00 (Asia/Tbilisi)",
    ]


async def test_run_reports(db_commit):
    for command in ("clients", "tokens", "events", "revoke-all", "after-restore"):
        lines: list[str] = []
        assert await run([command], db_commit, lines.append) == 0
        assert lines
