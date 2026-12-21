"""OAuth secrets: the Fernet key from `OAUTH_KEY`, scrypt, TOTP (`docs/architecture/oauth.md`
«Secrets», «Password, TOTP»)."""

import asyncio
import base64
import logging
import threading
import time
from urllib.parse import parse_qs, urlsplit

import pytest
from cryptography.fernet import Fernet, InvalidToken

from app.oauth import config, secret

pytestmark = pytest.mark.anyio

# Fixed (not `generate_key()`): parametrize ids must match across xdist workers.
GOOD_KEY = "q0Z3Yx8cVJm1t2N_4bWk-7aLpR9sEoHuGdIfKjMnXyA="


def test_good_key_gives_fernet(caplog):
    caplog.set_level(logging.DEBUG)
    fernet = config.load_fernet({"OAUTH_KEY": GOOD_KEY})
    assert fernet is not None
    assert Fernet(GOOD_KEY).decrypt(fernet.encrypt(b"totp")) == b"totp"
    assert caplog.records == []


@pytest.mark.parametrize("env", [{}, {"OAUTH_KEY": ""}])
def test_missing_key_is_none_with_one_line(caplog, env):
    caplog.set_level(logging.DEBUG)
    assert config.load_fernet(env) is None
    assert [r.getMessage() for r in caplog.records] == ["OAUTH_KEY not set: OAuth login off"]


@pytest.mark.parametrize(
    "value",
    [
        GOOD_KEY[:-1],  # no padding
        GOOD_KEY[:-2] + "=",  # 42 chars + "="
        "A" + GOOD_KEY,  # 45 chars
        GOOD_KEY.replace(GOOD_KEY[0], "+", 1),  # standard, not urlsafe base64
        GOOD_KEY + "\n",
        " " + GOOD_KEY,
        "s3cret-not-a-key-" * 3,
    ],
)
def test_bad_key_is_none_without_value_in_log(caplog, value):
    caplog.set_level(logging.DEBUG)
    assert config.load_fernet({"OAUTH_KEY": value}) is None
    assert len(caplog.records) == 1
    assert "OAUTH_KEY invalid" in caplog.records[0].getMessage()
    assert value.strip() not in caplog.text
    assert value.strip()[:16] not in caplog.text


# --- secret.py: scrypt, TOTP, Fernet wrap (oauth.md «Password, TOTP») ---

RFC_SECRET = b"12345678901234567890"  # RFC 6238 appendix B, SHA1


@pytest.mark.parametrize(
    ("at", "code"),
    [
        (59, "287082"),
        (1111111109, "081804"),
        (1111111111, "050471"),
        (1234567890, "005924"),
        (2000000000, "279037"),
        (20000000000, "353130"),
    ],
)
def test_totp_rfc6238_sha1_vectors(at, code):
    assert secret.totp_code(RFC_SECRET, at // 30) == code
    assert secret.check_totp(RFC_SECRET, code, now=at) == at // 30


def test_totp_window_is_one_step_each_side():
    now = 1234567890
    step = now // 30
    for delta in (-1, 0, 1):
        code = secret.totp_code(RFC_SECRET, step + delta)
        assert secret.check_totp(RFC_SECRET, code, now=now) == step + delta
    for delta in (-2, 2):
        assert (
            secret.check_totp(RFC_SECRET, secret.totp_code(RFC_SECRET, step + delta), now=now)
            is None
        )


@pytest.mark.parametrize("code", ["", "05924", "0059240", " 005924", "00592a", "٠٠٥٩٢٤"])
def test_totp_malformed_code_is_none(code):
    assert secret.check_totp(RFC_SECRET, code, now=1234567890) is None


def test_otpauth_uri_and_base32():
    raw = secret.new_totp_secret()
    assert len(raw) == secret.TOTP_SECRET_BYTES
    b32 = secret.b32(raw)
    assert "=" not in b32
    assert base64.b32decode(b32) == raw
    uri = secret.otpauth_uri(raw, "me@x y")
    assert uri.startswith("otpauth://totp/tg-reader:me%40x%20y?")
    query = parse_qs(urlsplit(uri).query)
    assert query == {
        "secret": [b32],
        "issuer": ["tg-reader"],
        "algorithm": ["SHA1"],
        "digits": ["6"],
        "period": ["30"],
    }


async def test_hash_round_trip():
    stored = await secret.hash_password("correct horse battery staple")
    assert stored.startswith("scrypt$16384$8$1$")
    assert "correct" not in stored
    assert await secret.check_password("correct horse battery staple", stored)
    assert not await secret.check_password("correct horse battery stapl", stored)
    assert await secret.hash_password("correct horse battery staple") != stored  # salt


async def test_hash_params_come_from_the_string():
    salt = b"s" * 16
    key = secret._scrypt("pw", salt, 2**10, 4, 1, 32)
    stored = (
        f"scrypt${2**10}$4$1${base64.b64encode(salt).decode()}${base64.b64encode(key).decode()}"
    )
    assert await secret.check_password("pw", stored)
    assert not await secret.check_password("pw2", stored)


@pytest.mark.parametrize(
    "stored",
    [
        "",
        "plain",
        "bcrypt$16384$8$1$AAAA$AAAA",
        "scrypt$x$8$1$AAAA$AAAA",
        "scrypt$16384$8$1$!!$AAAA",
        f"scrypt${2**20}$8$1$AAAA$AAAA",
        f"scrypt${2**80}$8$1$AAAA$AAAA",
    ],
)
async def test_malformed_hash_is_false(stored):
    assert not await secret.check_password("pw", stored)


async def test_unknown_login_runs_scrypt_and_is_false(monkeypatch):
    calls = []
    real = secret._scrypt

    def counting(*args):
        calls.append(args[2:])
        return real(*args)

    monkeypatch.setattr(secret, "_scrypt", counting)
    assert not await secret.check_password("pw", None)
    assert calls == [(secret.SCRYPT_N, secret.SCRYPT_R, secret.SCRYPT_P, secret.KEY_BYTES)]


async def test_scrypt_runs_one_at_a_time(monkeypatch):
    monkeypatch.setattr(secret, "_LOCK", asyncio.Semaphore(1))
    running, peak = 0, 0
    guard = threading.Lock()

    def slow(*args):
        nonlocal running, peak
        with guard:
            running += 1
            peak = max(peak, running)
        time.sleep(0.05)
        with guard:
            running -= 1
        return bytes(32)

    monkeypatch.setattr(secret, "_scrypt", slow)
    await asyncio.gather(*(secret.hash_password("pw") for _ in range(3)))
    assert peak == 1


def test_fernet_wrap(monkeypatch):
    monkeypatch.setattr(config, "fernet", Fernet(GOOD_KEY))
    raw = secret.new_totp_secret()
    token = secret.encrypt(raw)
    assert raw not in token
    assert secret.decrypt(token) == raw
    assert secret.decrypt(memoryview(token)) == raw
    monkeypatch.setattr(config, "fernet", Fernet(Fernet.generate_key()))
    with pytest.raises(InvalidToken):
        secret.decrypt(token)
    monkeypatch.setattr(config, "fernet", None)
    with pytest.raises(RuntimeError):
        secret.encrypt(raw)
    with pytest.raises(RuntimeError):
        secret.decrypt(token)
