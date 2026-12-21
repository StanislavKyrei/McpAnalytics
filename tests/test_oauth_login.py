"""OAuth login (`app/oauth/login.py`): `login_attempts` limits, `users` password + TOTP check
(`docs/architecture/oauth.md` «Login»)."""

import time

import pytest
from cryptography.fernet import Fernet

from app.common.state import set_state
from app.oauth import config, login, secret

pytestmark = pytest.mark.anyio

KEY = "q0Z3Yx8cVJm1t2N_4bWk-7aLpR9sEoHuGdIfKjMnXyA="
OTHER_KEY = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
PASSWORD = "correct horse battery staple"
TOTP = b"12345678901234567890"
IP = "203.0.113.7"
ADD_USER = (
    "INSERT INTO users (login, reader_id, password_hash, totp_secret)"
    " VALUES ('owner', 1, %s, %s) RETURNING id"
)
ROWS = "SELECT key, count, fails, extract(epoch FROM next_at - now()) FROM login_attempts"


@pytest.fixture
def fernet(monkeypatch):
    monkeypatch.setattr(config, "fernet", Fernet(KEY))


@pytest.fixture
async def user(db, fernet):
    """The owner (reader 1) with `PASSWORD` and the TOTP secret `TOTP`."""
    stored = await secret.hash_password(PASSWORD)
    await db.execute(ADD_USER, (stored, secret.encrypt(TOTP)))


def _code(shift: int = 0) -> str:
    return secret.totp_code(TOTP, int(time.time() // secret.TOTP_STEP_S) + shift)


async def _rows(db) -> dict[str, tuple[int, int, float | None]]:
    """key → (count, fails, seconds until `next_at` or None)."""
    rows = await (await db.execute(ROWS)).fetchall()
    return {k: (c, f, None if wait is None else float(wait)) for k, c, f, wait in rows}


async def _last_step(db) -> int:
    return (await (await db.execute("SELECT last_totp_step FROM users")).fetchone())[0]


@pytest.mark.parametrize(
    ("ip", "key"),
    [
        ("203.0.113.7", "203.0.113.7"),
        ("2001:db8:1:2:3:4:5:6", "2001:db8:1:2::/64"),
        ("2001:DB8:1:2::ffff", "2001:db8:1:2::/64"),
        ("::ffff:198.51.100.1", "198.51.100.1"),
        ("testclient", "unknown"),
        (None, "unknown"),
    ],
)
def test_ip_key(ip, key):
    assert login.ip_key(ip) == key


async def test_attempt_counts_on_both_keys_with_delay(db):
    """An admitted attempt is a failure until success: count, fails, `next_at` on the IP key
    and `global`; within the delay the next attempt is refused and not counted."""
    assert await login.count_attempt(db, IP) is True
    assert await _rows(db) == {IP: (1, 1, 2.0), "global": (1, 1, 2.0)}
    assert await login.count_attempt(db, IP) is False
    assert await login.count_attempt(db, "198.51.100.9") is False  # the global delay
    assert await _rows(db) == {IP: (1, 1, 2.0), "global": (1, 1, 2.0), "198.51.100.9": (0, 0, None)}


async def test_delay_doubles_up_to_the_ceiling(db):
    await set_state(db, "login_delay_max_s", 10)
    waits = []
    for _ in range(5):
        await db.execute("UPDATE login_attempts SET next_at = now() - interval '1 second'")
        assert await login.count_attempt(db, IP) is True
        waits.append((await _rows(db))[IP][2])
    assert waits == [2.0, 4.0, 8.0, 10.0, 10.0]
    # a huge fail count does not overflow
    await db.execute("UPDATE login_attempts SET fails = 5000, next_at = NULL")
    assert await login.count_attempt(db, IP) is True
    assert (await _rows(db))["global"] == (6, 5001, 10.0)


async def test_ip_ceiling_refuses_that_key_only(db):
    await set_state(db, "login_ip_per_hour", 2)
    for _ in range(2):
        assert await login.count_attempt(db, IP) is True
        await db.execute("UPDATE login_attempts SET next_at = NULL")
    assert await login.count_attempt(db, IP) is False
    assert await login.count_attempt(db, "2001:db8::1") is True
    rows = await _rows(db)
    assert rows[IP][:2] == (2, 2)
    assert rows["2001:db8::/64"][:2] == (1, 1)
    assert rows["global"][:2] == (3, 3)


async def test_global_ceiling_refuses_every_key(db):
    await set_state(db, "login_per_hour", 1)
    assert await login.count_attempt(db, IP) is True
    await db.execute("UPDATE login_attempts SET next_at = NULL")
    assert await login.count_attempt(db, "198.51.100.9") is False
    assert (await _rows(db))["198.51.100.9"][:2] == (0, 0)


async def test_old_window_is_cleaned_on_write(db):
    """A row past its hour window with its delay over is deleted: count and fails restart.
    A running delay keeps the row (and refuses)."""
    old = "INSERT INTO login_attempts VALUES (%s, now() - interval '2 hours', 10, 7, %s)"
    await db.execute(old, ("global", None))
    await db.execute(old, ("198.51.100.9", "2100-01-01"))
    await db.execute(old, (IP, "2000-01-01"))
    assert await login.count_attempt(db, IP) is True
    rows = await _rows(db)
    assert rows[IP] == (1, 1, 2.0)
    assert rows["global"] == (1, 1, 2.0)
    assert rows["198.51.100.9"][:2] == (10, 7)
    await db.execute("UPDATE login_attempts SET next_at = NULL WHERE key = 'global'")
    assert await login.count_attempt(db, "198.51.100.9") is False


async def test_limit_refuses_before_scrypt(db, monkeypatch):
    """The limits never run scrypt: a refused attempt costs no hashing."""

    def boom(*args):
        raise AssertionError("scrypt called")

    monkeypatch.setattr(secret, "_scrypt", boom)
    await set_state(db, "login_ip_per_hour", 1)
    assert await login.count_attempt(db, IP) is True
    await db.execute("UPDATE login_attempts SET next_at = NULL")
    assert await login.count_attempt(db, IP) is False
    assert await login.count_attempt(db, "198.51.100.9") is True
    assert await login.count_attempt(db, "198.51.100.9") is False  # the delay


async def test_success_gives_subject_and_resets_fails(db, user):
    assert await login.count_attempt(db, IP) is True
    assert await login.count_attempt(db, "198.51.100.9") is False  # global delay
    await db.execute("UPDATE login_attempts SET next_at = NULL")
    assert await login.count_attempt(db, "198.51.100.9") is True
    step = int(time.time() // secret.TOTP_STEP_S)
    assert await login.check_login(db, "owner", PASSWORD, secret.totp_code(TOTP, step), IP) == "1"
    rows = await _rows(db)
    assert rows[IP] == (1, 0, None)
    assert rows["global"] == (2, 0, None)
    assert rows["198.51.100.9"] == (1, 1, 2.0)  # another IP keeps its failure
    assert await _last_step(db) == step


async def test_wrong_password_or_login_fails_without_totp_use(db, user):
    assert await login.count_attempt(db, IP) is True
    assert await login.check_login(db, "owner", PASSWORD + "x", _code(), IP) is None
    assert await login.check_login(db, "nobody", PASSWORD, _code(), IP) is None
    assert await _last_step(db) == 0
    assert (await _rows(db))[IP] == (1, 1, 2.0)  # the failure stays


@pytest.mark.parametrize("shift", [-3, 2, None])
async def test_wrong_totp_fails(db, user, shift):
    code = "12345a" if shift is None else _code(shift)
    assert await login.check_login(db, "owner", PASSWORD, code, IP) is None
    assert await _last_step(db) == 0


async def test_totp_step_replay_fails(db, user):
    """A code is good once: the same step, or an older one, after a success fails."""
    code = _code()
    assert await login.check_login(db, "owner", PASSWORD, code, IP) == "1"
    step = await _last_step(db)
    assert await login.check_login(db, "owner", PASSWORD, code, IP) is None
    assert await login.check_login(db, "owner", PASSWORD, _code(-1), IP) is None
    assert await _last_step(db) == step


async def test_other_key_fails(db, user, monkeypatch):
    monkeypatch.setattr(config, "fernet", Fernet(OTHER_KEY))
    assert await login.check_login(db, "owner", PASSWORD, _code(), IP) is None
    assert await _last_step(db) == 0
