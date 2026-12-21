"""Login secrets (`docs/architecture/oauth.md` «Password, TOTP», «Secrets»): scrypt password
hashes, TOTP (RFC 6238) and the Fernet wrap of the TOTP secret.

Constants are code constants (plan «Assumptions»), not `state` keys. Nothing here logs.
"""

import asyncio
import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote, urlencode

from app.oauth import config

# scrypt: 128·N·r·p = 16 MiB per hash; one at a time (`mcp` `mem_limit` 256m).
SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_MAXMEM = 64 * 1024 * 1024
SALT_BYTES = 16
KEY_BYTES = 32
# TOTP: SHA1, 30 s step, 6 digits, ±1 step.
TOTP_STEP_S = 30
TOTP_DIGITS = 6
TOTP_WINDOW = 1
TOTP_SECRET_BYTES = 20
TOTP_ISSUER = "tg-reader"

_LOCK = asyncio.Semaphore(1)


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int, size: int) -> bytes:
    return hashlib.scrypt(
        password.encode(), salt=salt, n=n, r=r, p=p, maxmem=SCRYPT_MAXMEM, dklen=size
    )


# Checked for an unknown login: same scrypt cost, never matches (the zero key).
DUMMY_HASH = (
    f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64(bytes(SALT_BYTES))}${_b64(bytes(KEY_BYTES))}"
)


def _hash(password: str) -> str:
    salt = secrets.token_bytes(SALT_BYTES)
    key = _scrypt(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P, KEY_BYTES)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64(salt)}${_b64(key)}"


def _check(password: str, stored: str) -> bool:
    """scrypt with the parameters of `stored` (`scrypt$N$r$p$salt$key`); malformed → False."""
    try:
        name, n, r, p, salt, key = stored.split("$")
        if name != "scrypt":
            return False
        want = base64.b64decode(key, validate=True)
        got = _scrypt(
            password, base64.b64decode(salt, validate=True), int(n), int(r), int(p), len(want)
        )
    except (ValueError, TypeError):  # bad split, int, base64; params scrypt refuses
        return False
    return hmac.compare_digest(got, want)


async def hash_password(password: str) -> str:
    """scrypt hash string with its parameters, off the event loop, one at a time."""
    async with _LOCK:
        return await asyncio.to_thread(_hash, password)


async def check_password(password: str, stored: str | None) -> bool:
    """True if `password` matches `stored`. None (unknown login) checks `DUMMY_HASH`: same
    cost, always False."""
    async with _LOCK:
        ok = await asyncio.to_thread(_check, password, stored or DUMMY_HASH)
    return ok and stored is not None


def new_totp_secret() -> bytes:
    return secrets.token_bytes(TOTP_SECRET_BYTES)


def b32(secret: bytes) -> str:
    """Base32 without padding, as authenticator apps take it."""
    return base64.b32encode(secret).decode("ascii").rstrip("=")


def totp_code(secret: bytes, step: int) -> str:
    """RFC 4226 HOTP of `step` (RFC 6238 counter), SHA1, `TOTP_DIGITS` digits."""
    mac = hmac.digest(secret, struct.pack(">Q", step), "sha1")
    offset = mac[-1] & 0x0F
    value = struct.unpack(">I", mac[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10**TOTP_DIGITS).zfill(TOTP_DIGITS)


def check_totp(secret: bytes, code: str, now: float | None = None) -> int | None:
    """The step (±`TOTP_WINDOW` around `now`) whose code equals `code`, or None. The caller
    guards replay with `users.last_totp_step`."""
    if not (len(code) == TOTP_DIGITS and code.isascii() and code.isdigit()):
        return None
    current = int((time.time() if now is None else now) // TOTP_STEP_S)
    matched = None
    for step in range(current - TOTP_WINDOW, current + TOTP_WINDOW + 1):
        if hmac.compare_digest(totp_code(secret, step), code) and matched is None:
            matched = step
    return matched


def otpauth_uri(secret: bytes, login: str) -> str:
    """`otpauth://totp/…` for the authenticator app; printed once, never stored."""
    query = urlencode(
        {
            "secret": b32(secret),
            "issuer": TOTP_ISSUER,
            "algorithm": "SHA1",
            "digits": TOTP_DIGITS,
            "period": TOTP_STEP_S,
        }
    )
    return f"otpauth://totp/{quote(TOTP_ISSUER)}:{quote(login, safe='')}?{query}"


def _fernet():
    if config.fernet is None:
        raise RuntimeError("OAUTH_KEY not set")
    return config.fernet


def encrypt(secret: bytes) -> bytes:
    """Fernet token of the TOTP secret for `users.totp_secret`; no key → RuntimeError."""
    return _fernet().encrypt(secret)


def decrypt(token: bytes) -> bytes:
    """The TOTP secret back; no key → RuntimeError, another key or a bad token →
    `cryptography.fernet.InvalidToken`."""
    return _fernet().decrypt(bytes(token))
